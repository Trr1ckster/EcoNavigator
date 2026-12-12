"""Параметры автомобиля, двигателя и топлива для модели EcoNavigator."""
from dataclasses import dataclass


@dataclass(frozen=True)
class VehicleModel:
    """Параметры условного бензинового автомобиля."""

    vehicle_mass_kg: float = 1500.0
    cargo_mass_kg: float = 200.0
    # Резерв для самостоятельного расчёта без дорожных данных.
    cruise_speed_kmh: float = 100.0
    rolling_resistance: float = 0.012
    drag_area_m2: float = 0.65
    air_density_kg_m3: float = 1.225
    fuel_density_kg_l: float = 0.75
    lhv_mj_kg: float = 42.7
    max_engine_power_kw: float = 100.0
    drivetrain_efficiency: float = 0.90

    @property
    def total_mass_kg(self) -> float:
        return self.vehicle_mass_kg + self.cargo_mass_kg
