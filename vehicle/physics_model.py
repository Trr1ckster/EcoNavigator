"""Расчёт профиля скорости и расхода топлива для условно ровной дороги.

Уклон и высота не моделируются: сопротивление включает качение и аэродинамику.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from vehicle.vehicle_model import VehicleModel

# Кривая удельного расхода топлива (BSFC) по доле номинальной мощности.
BSFC_LOAD = np.array((0.0, 0.10, 0.20, 0.35, 0.60, 1.0), dtype=float)
BSFC_G_KWH = np.array((460.0, 340.0, 275.0, 250.0, 265.0, 300.0), dtype=float)
GRAVITY = 9.81


def _resistance(speed_m_s: np.ndarray, vehicle: VehicleModel) -> np.ndarray:
    """Сила сопротивления на ровной дороге: качение + аэродинамика, Н."""
    rolling = vehicle.total_mass_kg * GRAVITY * vehicle.rolling_resistance
    drag = 0.5 * vehicle.air_density_kg_m3 * vehicle.drag_area_m2 * speed_m_s**2
    return rolling + drag


def _efficiency(power_kw: np.ndarray, vehicle: VehicleModel) -> np.ndarray:
    """КПД двигателя по удельному расходу топлива BSFC."""
    load = np.clip(power_kw / vehicle.max_engine_power_kw, 0.0, 1.0)
    bsfc = np.interp(load, BSFC_LOAD, BSFC_G_KWH)
    return 3.6 / (bsfc / 1000.0 * vehicle.lhv_mj_kg)


def fuel_l100km(speed_kmh: np.ndarray | float, vehicle: VehicleModel) -> np.ndarray:
    """Расход топлива, л/100 км, на ровной дороге при заданной скорости."""
    speed_kmh = np.asarray(speed_kmh, dtype=float)
    speed_m_s = np.maximum(speed_kmh, 1.0) / 3.6
    force = _resistance(speed_m_s, vehicle)
    power_kw = force * speed_m_s / (1000.0 * vehicle.drivetrain_efficiency)
    energy_mj_l = vehicle.lhv_mj_kg * vehicle.fuel_density_kg_l
    fuel_l_h = power_kw / _efficiency(power_kw, vehicle) * 3.6 / energy_mj_l
    return np.where(speed_kmh > 0, fuel_l_h / np.maximum(speed_kmh, 1.0) * 100.0, 0.0)


def calculate_trip_profile(
    coordinates: list[tuple[float, float]],
    vehicle: VehicleModel,
    segment_distances_m: list[float] | None = None,
    segment_speeds_kmh: list[float] | None = None,
) -> tuple[pd.DataFrame, dict]:
    """Рассчитывает скорость, время и топливо по координатам маршрута.

    coordinates: последовательность координат (latitude, longitude).
    segment_distances_m: расстояния между соседними точками. Если не переданы,
    используются геодезические расстояния.
    """
    if len(coordinates) < 2:
        raise ValueError("Для расчёта нужны минимум две координаты маршрута.")

    latitudes = np.array([point[0] for point in coordinates], dtype=float)
    longitudes = np.array([point[1] for point in coordinates], dtype=float)
    if not np.isfinite(latitudes).all() or not np.isfinite(longitudes).all():
        raise ValueError("Координаты маршрута содержат некорректные значения.")

    if segment_distances_m is None:
        from geopy.distance import geodesic

        step_m = np.zeros(len(coordinates), dtype=float)
        points = list(zip(latitudes, longitudes))
        for index, (previous, current) in enumerate(zip(points, points[1:]), start=1):
            step_m[index] = geodesic(previous, current).meters
    else:
        supplied_steps = np.asarray(segment_distances_m, dtype=float)
        if (
            len(supplied_steps) != len(coordinates) - 1
            or not np.isfinite(supplied_steps).all()
            or np.any(supplied_steps <= 0)
        ):
            raise ValueError(
                "Длины сегментов должны быть положительными и соответствовать точкам маршрута."
            )
        step_m = np.concatenate(([0.0], supplied_steps))

    distance_m = np.cumsum(step_m)
    distance_m[0] = 0.0
    if distance_m[-1] <= 0:
        raise ValueError("Длина маршрута должна быть больше нуля.")

    frame = pd.DataFrame({"latitude": latitudes, "longitude": longitudes})
    if segment_speeds_kmh is None:
        speeds = np.full(len(frame) - 1, vehicle.cruise_speed_kmh, dtype=float)
    else:
        speeds = np.asarray(segment_speeds_kmh, dtype=float)
    if speeds.shape != (len(frame) - 1,) or not np.isfinite(speeds).all() or np.any(speeds <= 0):
        raise ValueError("Каждому отрезку нужна положительная скорость.")

    # Значение в строке i описывает весь отрезок от i-1 до i.
    speed = np.insert(speeds, 0, speeds[0])
    consumption = fuel_l100km(speed, vehicle)
    fuel_segment = consumption * step_m / 100000
    time_segment_s = step_m * 3.6 / speed

    frame["dist_km"] = distance_m / 1000.0
    frame["speed"] = speed
    frame["fuel"] = consumption
    frame["fuel_total"] = np.cumsum(fuel_segment)
    frame["time_min"] = np.cumsum(time_segment_s) / 60.0

    distance_km = float(frame["dist_km"].iloc[-1])
    time_h = float(frame["time_min"].iloc[-1]) / 60.0
    fuel_l = float(frame["fuel_total"].iloc[-1])
    summary = {
        "distance_km": distance_km,
        "time_h": time_h,
        "fuel_l": fuel_l,
        "avg_consumption_l_100km": fuel_l / distance_km * 100.0,
        "avg_speed_kmh": distance_km / time_h if time_h > 0 else 0.0,
    }
    return frame, summary
