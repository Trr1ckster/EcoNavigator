"""Равномерное сэмплирование геометрии маршрута OSRM."""
from __future__ import annotations

import numpy as np
from geopy.distance import geodesic


def sample_route_profile(
    coordinates: list[tuple[float, float]],
    target_spacing_m: float = 400.0,
    max_points: int = 600,
) -> tuple[list[tuple[float, float]], list[float]]:
    """Равномерно пересэмплирует линию, сохраняя расстояния между точками."""
    if len(coordinates) < 2:
        raise ValueError("OSRM вернул недостаточно точек геометрии маршрута.")
    if target_spacing_m <= 0 or max_points < 2:
        raise ValueError("Параметры сэмплирования должны быть положительными.")

    points = np.asarray(coordinates, dtype=float)
    if not np.isfinite(points).all():
        raise ValueError("Геометрия маршрута содержит некорректные координаты.")

    segment_m = np.zeros(len(points), dtype=float)
    for index in range(1, len(points)):
        segment_m[index] = geodesic(points[index - 1], points[index]).meters
    cumulative_m = np.cumsum(segment_m)
    total_m = float(cumulative_m[-1])
    if total_m <= 0:
        raise ValueError("Не удалось определить длину геометрии маршрута.")

    count = min(max_points, max(2, int(np.ceil(total_m / target_spacing_m)) + 1))
    sample_distance = np.linspace(0.0, total_m, count)
    latitudes = np.interp(sample_distance, cumulative_m, points[:, 0])
    longitudes = np.interp(sample_distance, cumulative_m, points[:, 1])
    sampled_coordinates = list(zip(latitudes.tolist(), longitudes.tolist()))
    segment_distances = np.diff(sample_distance).tolist()
    return sampled_coordinates, segment_distances
