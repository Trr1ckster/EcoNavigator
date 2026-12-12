"""OSRM client with best-effort generation of genuinely distinct alternatives."""
from __future__ import annotations

import math
import os
from typing import Iterable

import requests

from routing.geocoder import CITIES
from routing.russia import point_in_russia, route_in_russia
from routing.valhalla import prefer_free

OSRM_URL = os.getenv("OSRM_URL", "https://router.project-osrm.org/route/v1/driving").rstrip("/")
REQUEST_TIMEOUT_S = 45
MAX_CORRIDOR_ATTEMPTS = 4


def _haversine_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    value = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 6371.0088 * 2 * math.asin(min(1.0, math.sqrt(value)))


def _sample_polyline(points: list[tuple[float, float]], count: int = 36) -> list[tuple[float, float]]:
    if len(points) < 2:
        return points
    lengths = [_haversine_km(points[i - 1], points[i]) for i in range(1, len(points))]
    total = sum(lengths)
    if total <= 0:
        return [points[0]] * count
    cumulative = [0.0]
    for length in lengths:
        cumulative.append(cumulative[-1] + length)

    sampled: list[tuple[float, float]] = []
    for target in (total * i / (count - 1) for i in range(count)):
        segment = 0
        while segment < len(lengths) - 1 and cumulative[segment + 1] < target:
            segment += 1
        segment_length = lengths[segment]
        fraction = 0.0 if segment_length <= 0 else (target - cumulative[segment]) / segment_length
        p1, p2 = points[segment], points[segment + 1]
        sampled.append((
            p1[0] + (p2[0] - p1[0]) * fraction,
            p1[1] + (p2[1] - p1[1]) * fraction,
        ))
    return sampled


def _route_separation_km(
    first: list[tuple[float, float]], second: list[tuple[float, float]]
) -> float:
    """Symmetric mean distance between sampled route lines, in kilometres."""
    a = _sample_polyline(first)
    b = _sample_polyline(second)
    if not a or not b:
        return 0.0

    def mean_nearest(source: list[tuple[float, float]], target: list[tuple[float, float]]) -> float:
        return sum(min(_haversine_km(p, q) for q in target) for p in source) / len(source)

    return (mean_nearest(a, b) + mean_nearest(b, a)) / 2


def _is_distinct(candidate: dict, existing: Iterable[dict]) -> bool:
    candidate_distance = float(candidate.get("distance_km", 0.0))
    for route in existing:
        base_distance = float(route.get("distance_km", 0.0))
        if base_distance <= 0 or candidate_distance <= 0:
            continue
        # Ignore implausibly long detours introduced only to manufacture a variant.
        ratio = max(candidate_distance, base_distance) / min(candidate_distance, base_distance)
        if ratio > 2.5:
            return False
        separation = _route_separation_km(candidate["coordinates"], route["coordinates"])
        if separation < 0.075:
            return False
    return True


def _parse_route(route: dict, index: int, avoid_tolls: bool) -> dict:
    steps: list[dict] = []
    toll_segments: list[list[tuple[float, float]]] = []
    toll_distance_m = 0.0
    toll_metadata_available = False

    for leg in route.get("legs", []):
        annotation = leg.get("annotation") or {}
        nodes = annotation.get("nodes", [])
        offset = 0
        for step in leg.get("steps", []):
            distance_m = float(step.get("distance", 0) or 0)
            duration_s = float(step.get("duration", 0) or 0)
            if distance_m <= 0:
                continue
            geometry = step.get("geometry") or {}
            segment = [(float(lat), float(lon)) for lon, lat in geometry.get("coordinates", [])]
            # OSRM documents road classes on each intersection. The first intersection
            # of a step is its maneuver point; its `classes` describe the road leaving it.
            # Some compatible deployments may also expose a direct step-level `classes` list.
            classes = step.get("classes")
            if classes is None:
                intersections = step.get("intersections") or []
                if intersections and "classes" in intersections[0]:
                    classes = intersections[0].get("classes") or []
            if classes is not None:
                toll_metadata_available = True
                if "toll" in classes:
                    toll_distance_m += distance_m
                    if len(segment) >= 2:
                        toll_segments.append(segment)
            edges = max(0, len(segment) - 1)
            distances = annotation.get("distance", [])[offset:offset + edges]
            if len(distances) != edges:
                distances = [_haversine_km(a, b) * 1000 for a, b in zip(segment, segment[1:])]
            steps.append({
                "distance_km": distance_m / 1000,
                "duration_h": duration_s / 3600,
                "road_name": step.get("name") or step.get("ref") or "Без названия",
                "ref": step.get("ref", ""),
                "maxspeed": step.get("maxspeed"),
                "classes": classes,
                "geometry": segment,
                "nodes": nodes[offset:offset + edges + 1],
                "distances": distances,
            })
            offset += edges

    raw_coordinates = (route.get("geometry") or {}).get("coordinates", [])
    coordinates = [(float(lat), float(lon)) for lon, lat in raw_coordinates]
    if len(coordinates) < 2 or not any(p != coordinates[0] for p in coordinates[1:]):
        raise RuntimeError("OSRM вернул маршрут без геометрии.")

    toll_distance_km = toll_distance_m / 1000
    if toll_distance_km > 0:
        toll_status = "Платный участок найден"
    elif toll_metadata_available:
        toll_status = "Платные участки не обнаружены по данным OSM"
    else:
        toll_status = "Нет данных о платности участков"

    return {
        "name": f"Маршрут {index}",
        "distance_km": float(route.get("distance", 0)) / 1000,
        "duration_h": float(route.get("duration", 0)) / 3600,
        "steps": steps,
        "coordinates": coordinates,
        "toll_distance_km": toll_distance_km,
        "toll_detected": toll_distance_km > 0,
        "toll_metadata_available": toll_metadata_available,
        "toll_status": toll_status,
        "toll_segments": toll_segments,
        "avoid_tolls_requested": avoid_tolls,
    }


def _request_routes(
    coordinates: list[tuple[float, float]],
    avoid_tolls: bool,
    alternatives: int = 3,
) -> list[dict]:
    # OSRM takes longitude,latitude; our application uses latitude,longitude.
    path = ";".join(f"{lon:.6f},{lat:.6f}" for lat, lon in coordinates)
    params = {
        "alternatives": str(alternatives if len(coordinates) == 2 else "false"),
        "steps": "true",
        "annotations": "nodes,distance",
        "overview": "full",
        "geometries": "geojson",
    }
    if avoid_tolls:
        params["exclude"] = "toll"

    try:
        response = requests.get(f"{OSRM_URL}/{path}", params=params, timeout=REQUEST_TIMEOUT_S)
        response.raise_for_status()
        payload = response.json()
    except requests.RequestException as exc:
        if avoid_tolls and getattr(exc, "response", None) is not None:
            try:
                error_payload = exc.response.json()
            except ValueError:
                error_payload = {}
            if error_payload.get("code") == "InvalidOptions":
                raise RuntimeError(
                    "Сервер маршрутизации не поддерживает исключение платных дорог (exclude=toll). "
                    "Используйте OSRM-сервер с автомобильным профилем, где класс toll включён в excludable."
                ) from exc
        raise RuntimeError(f"Ошибка запроса к OSRM: {exc}") from exc

    if payload.get("code") != "Ok" or not payload.get("routes"):
        code = payload.get("code", "неизвестная ошибка")
        message = payload.get("message", "")
        if avoid_tolls and code in {"InvalidOptions", "InvalidQuery"}:
            raise RuntimeError(
                "OSRM не смог исключить платные дороги. Проверьте поддержку exclude=toll "
                f"на сервере. Ответ: {code} {message}"
            )
        if code == "NoRoute":
            return []
        raise RuntimeError(f"OSRM не вернул маршрут: {code}. {message}")
    return payload["routes"]


def _corridor_waypoints(
    start: tuple[float, float], end: tuple[float, float]
) -> list[tuple[float, float]]:
    """Create candidate via-points on both sides of the straight-line corridor."""
    direct_km = _haversine_km(start, end)
    if direct_km < 0.05:
        return []

    mean_lat = math.radians((start[0] + end[0]) / 2)
    dx = (end[1] - start[1]) * math.cos(mean_lat)
    dy = end[0] - start[0]
    norm = math.hypot(dx, dy)
    if norm <= 1e-12:
        return []
    # Perpendicular unit vector in local equirectangular coordinates.
    perp_x, perp_y = -dy / norm, dx / norm
    offset_km = max(0.25, min(18.0, direct_km * 0.08))
    candidates = []
    for fraction, sign in ((0.38, 1), (0.62, -1), (0.62, 1), (0.38, -1)):
        lat = start[0] + (end[0] - start[0]) * fraction
        lon = start[1] + (end[1] - start[1]) * fraction
        shifted_lat = lat + sign * perp_y * offset_km / 111.0
        shifted_lon = lon + sign * perp_x * offset_km / (111.0 * max(0.2, math.cos(math.radians(lat))))
        candidates.append((shifted_lat, shifted_lon))
    return candidates[:MAX_CORRIDOR_ATTEMPTS]


def _domestic_waypoints(start, end):
    """Опорные точки трасс Р-402, Р-255, Р-297 и А-370."""
    names = (
        "Тюмень", "Ишим", "Омск", "Кемерово", "Чита", "Могоча",
        "Сковородино", "Белогорск (Амурская обл)", "Облучье", "Биробиджан",
        "Хабаровск", "Уссурийск",
    )
    def corridor_position(point):
        lat, lon = point
        # От Хабаровска дорога к Владивостоку поворачивает на юго-запад.
        return 135.1 + (48.4 - lat) if lon >= 130 and lat < 48.4 else lon

    start_position, end_position = map(corridor_position, (start, end))
    low, high = sorted((start_position, end_position))
    points = [
        CITIES[name] for name in names
        if low + 0.1 < corridor_position(CITIES[name]) < high - 0.1
    ]
    return points if start_position < end_position else points[::-1]


def get_route_alternatives(
    start: tuple[float, float],
    end: tuple[float, float],
    *,
    avoid_tolls: bool = False,
    min_routes: int = 2,
    max_routes: int = 3,
    compare_tolls: bool = False,
) -> list[dict]:
    """Get OSRM alternatives, then try distinct corridor waypoints if fewer than requested.

    The fallback substantially improves the chance of returning two options, but no routing
    service can promise two physically different roads where the road graph has only one viable path.
    """
    if min_routes < 1 or max_routes < min_routes:
        raise ValueError("Некорректное количество требуемых маршрутов.")

    if _haversine_km(start, end) < 0.01:
        raise ValueError("Начало и конец совпадают. Выберите разные точки.")
    if not point_in_russia(start) or not point_in_russia(end):
        raise ValueError("Начало и конец маршрута должны находиться в России.")
    fallback = False
    try:
        raw_routes = _request_routes([start, end], avoid_tolls=avoid_tolls, alternatives=max_routes)
    except RuntimeError:
        if not avoid_tolls:
            raise
        raw_routes = []
    if avoid_tolls and not raw_routes:
        fallback = True
        raw_routes = prefer_free(start, end, max_routes)
        if not raw_routes:
            raw_routes = _request_routes([start, end], avoid_tolls=False, alternatives=max_routes)
    # Запрашиваем другой критерий поиска, даже если быстрых вариантов уже три.
    if compare_tolls and not avoid_tolls and max_routes > 1:
        try:
            free_routes = _request_routes([start, end], avoid_tolls=True, alternatives=1)
        except RuntimeError:
            free_routes = []
        if free_routes:
            free_routes = [dict(candidate, excluded_tolls=True) for candidate in free_routes]
        else:
            free_routes = prefer_free(start, end)
        raw_routes = raw_routes[:1] + free_routes + raw_routes[1:]

    results: list[dict] = []
    rejected_border = False

    def add_candidate(raw, excluded, via=False):
        nonlocal rejected_border
        try:
            candidate = _parse_route(raw, len(results) + 1, excluded)
        except (KeyError, TypeError, ValueError, RuntimeError):
            return
        if not route_in_russia(candidate["coordinates"]):
            rejected_border = True
            return
        if avoid_tolls and candidate["toll_detected"]:
            return
        if results and not _is_distinct(candidate, results):
            if raw.get("excluded_tolls") and candidate["coordinates"] == results[0]["coordinates"]:
                results[0]["avoid_tolls_requested"] = True
            return
        if via:
            candidate["generated_via_waypoint"] = True
        results.append(candidate)

    for raw in raw_routes:
        add_candidate(raw, (avoid_tolls and not fallback) or raw.get("excluded_tolls", False))
        if len(results) >= max_routes:
            break

    if not results and rejected_border:
        waypoints = _domestic_waypoints(start, end)
        if waypoints:
            coordinates = [start, *waypoints, end]
            use_exclusion = avoid_tolls and not fallback
            try:
                domestic = _request_routes(coordinates, avoid_tolls=use_exclusion, alternatives=1)
            except RuntimeError:
                domestic = []
            for raw in domestic[:1]:
                add_candidate(raw, use_exclusion, via=True)
            if results:
                return results

    if len(results) < min_routes and not fallback:
        for waypoint in _corridor_waypoints(start, end):
            if not point_in_russia(waypoint):
                continue
            try:
                candidates = _request_routes([start, waypoint, end], avoid_tolls=avoid_tolls, alternatives=1)
            except RuntimeError:
                # A via point can snap to an inaccessible road or fail to form a connected route.
                continue
            for raw in candidates:
                add_candidate(raw, avoid_tolls, via=True)
                if len(results) >= max_routes:
                    break
            if len(results) >= max_routes:
                break

    if not results and rejected_border:
        raise RuntimeError("Маршрут целиком по России не найден.")
    return results
