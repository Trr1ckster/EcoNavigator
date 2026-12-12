"""Атрибуты проезжей части и поиск альтернативы с предпочтением бесплатных дорог."""
from functools import lru_cache
import os
from time import monotonic, sleep

import requests

BASE_URL = os.getenv("VALHALLA_URL", "https://valhalla1.openstreetmap.de").rstrip("/")
HEADERS = {"X-Client-Id": "EcoNavigator-local", "User-Agent": "EcoNavigator/1.0"}


def _post(service, payload):
    response = requests.post(
        f"{BASE_URL}/{service}", json=payload, headers=HEADERS, timeout=(3, 12)
    )
    response.raise_for_status()
    return response.json()


def prefer_free(start, end, alternatives=1):
    if not BASE_URL:
        return []
    try:
        payload = _post("route", {
            "locations": [{"lat": lat, "lon": lon} for lat, lon in (start, end)],
            "costing": "auto", "costing_options": {"auto": {"use_tolls": 0}},
            "alternates": min(2, alternatives - 1),
            "format": "osrm", "shape_format": "geojson", "language": "ru-RU",
        })
        return (payload.get("routes") or []) if isinstance(payload, dict) else []
    except (requests.RequestException, ValueError):
        return []


def matched_attributes(points, response):
    matches = response.get("matched_points", [])
    edges = response.get("edges", [])
    attributes = {}
    if len(matches) != len(points):
        return attributes
    for i, (left, right) in enumerate(zip(matches, matches[1:])):
        if any(p.get("type") == "unmatched" or p.get("distance_from_trace_point", 100) > 20
               for p in (left, right)):
            continue
        first, last = left.get("edge_index"), right.get("edge_index")
        if first is None or last is None or not 0 <= first <= last < len(edges):
            continue
        if first < last and left.get("distance_along_edge", 0) >= 0.999:
            first += 1
        if first < last and right.get("distance_along_edge", 1) <= 0.001:
            last -= 1
        # Не переносим атрибуты через неподтверждённую смену дороги.
        if first != last:
            continue
        edge = edges[first]
        tags = {"highway": edge.get("road_class", ""), "density": edge.get("density")}
        if edge.get("use") == "living_street":
            tags["highway"] = "living_street"
        elif edge.get("use") == "ramp":
            tags["highway"] += "_link"
        if "toll" in edge:
            tags["toll"] = "yes" if edge["toll"] else "no"
        speed = edge.get("speed_limit")
        if not isinstance(speed, (int, float)) or not 0 < speed < 255:
            speed = None
        attributes[points[i], points[i + 1]] = (tags, speed)
    return attributes


@lru_cache(maxsize=48)
def _trace(points, hour):
    response = _post("trace_attributes", {
        "shape": [{"lat": lat, "lon": lon} for lat, lon in points],
        "costing": "auto", "shape_match": "map_snap",
        "filters": {"action": "include", "attributes": [
            "edge.speed_limit", "edge.toll", "edge.road_class", "edge.density", "edge.use",
            "matched.edge_index",
            "matched.type", "matched.distance_along_edge", "matched.distance_from_trace_point",
        ]},
    })
    return matched_attributes(points, response)


def _chunks(routes):
    for route in routes:
        points = []
        distance = 0
        for step in route["steps"]:
            geometry = step["geometry"]
            for i, (start, end) in enumerate(zip(geometry, geometry[1:])):
                length = step["distances"][i] if i < len(step["distances"]) else 0
                if points and (points[-1] != start or distance + length > 175000 or len(points) >= 1500):
                    yield tuple(points)
                    points = []
                    distance = 0
                if not points:
                    points.append(start)
                points.append(end)
                distance += length
        if points:
            yield tuple(points)


def trace_routes(routes):
    attributes = {}
    if not BASE_URL:
        return attributes
    next_call = 0
    for points in _chunks(routes):
        if all(pair in attributes for pair in zip(points, points[1:])):
            continue
        sleep(max(0, next_call - monotonic()))
        started = monotonic()
        try:
            attributes.update(_trace(points, int(started // 3600)))
        except requests.HTTPError as error:
            if error.response.status_code not in (400, 422):
                break
        except (requests.RequestException, ValueError):
            break
        if monotonic() - started > 0.01:
            next_call = started + 1
    return attributes
