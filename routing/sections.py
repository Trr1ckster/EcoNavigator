"""Привязка участков к направленным рёбрам дорожного графа."""
from datetime import date, datetime, timedelta, timezone
import math
import os
import re

import requests

from routing.tolls import crossing_roads, m11_station, matched_corridors, road_number
from routing.valhalla import trace_routes

OVERPASS_URL = os.getenv("OVERPASS_URL")
ROAD_TYPES = {
    "trunk_primary": "Скоростная дорога", "motorway": "Автомагистраль", "trunk": "Скоростная дорога",
    "primary": "Главная дорога", "secondary": "Второстепенная дорога",
    "tertiary": "Местная дорога", "residential": "Жилая улица",
    "living_street": "Жилая зона", "service": "Проезд",
    "construction": "Дорожные работы", "unclassified": "Местная дорога",
}


RU_LIMITS = {"ru:living_street": 20, "ru:urban": 60, "ru:rural": 90, "ru:motorway": 110}


def _limit(value):
    code = str(value).strip().lower()
    if code in RU_LIMITS:
        return RU_LIMITS[code]
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(km/h|км/ч|mph)?", str(value).strip())
    if not match:
        return None
    speed = float(match[1]) * (1.609344 if match[2] == "mph" else 1)
    return speed if 0 < speed < 400 else None


def _typical_speed(tags, kind, ref):
    """Оценка для легкового автомобиля, если на карте нет лимита или кода зоны."""
    road_type = tags.get("highway", "")
    if road_type == "living_street":
        return 20
    if kind == "Автомагистраль":
        return 110
    if road_type in {"residential", "service"} or road_type.endswith("_link"):
        return 60
    # Плотность дорожной сети Valhalla (0–15) — косвенный признак застройки.
    density = tags.get("density")
    if density is not None and density >= 8:
        return 60
    if ref or road_type in {"trunk", "primary", "secondary", "tertiary", "unclassified"}:
        return 90
    return 60


def way_index(elements):
    edges = {}
    for way in elements:
        tags = way.get("tags", {})
        nodes = way.get("nodes", [])
        for direction, ordered in (("forward", nodes), ("backward", nodes[::-1])):
            limit = _limit(tags.get(f"maxspeed:{direction}", tags.get("maxspeed")))
            if limit is None:
                limit = _limit(tags.get("maxspeed:type")) or _limit(tags.get("source:maxspeed"))
            for pair in zip(ordered, ordered[1:]):
                edges[pair] = (tags, limit)
    return edges


def load_road_data(routes):
    """Один запрос на все варианты. Применяем теги только при совпадении пары узлов."""
    if not OVERPASS_URL:
        return trace_routes(routes)
    ids = list(dict.fromkeys(
        node for route in routes for step in route["steps"] for node in step["nodes"]
        if isinstance(node, int) and node > 0
    ))
    if not ids:
        return trace_routes(routes)
    # Ограничиваем размер запроса на длинных маршрутах. Ответ содержит целые линии.
    stride = math.ceil(len(ids) / 12000)
    query_ids = ",".join(map(str, ids[::stride]))
    query = f'[out:json][timeout:10];node(id:{query_ids});way(bn)["highway"];out body;'
    try:
        response = requests.post(
            OVERPASS_URL, data={"data": query}, timeout=(3, 12),
            headers={"User-Agent": "EcoNavigator/1.0 (road attributes)"},
        )
        response.raise_for_status()
        ways = way_index(response.json().get("elements", []))
    except (requests.RequestException, ValueError):
        ways = {}
    if not ways:
        return trace_routes(routes)
    missing = [r for r in routes if not any(s["nodes"] for s in r["steps"])]
    if missing:
        ways.update(trace_routes(missing))
    return ways


def _mainline_limit(road, point, kind, limit, winter):
    """Сезонные ограничения основного хода. Координаты границ приближённые."""
    if point is None or kind in {"Съезд", "Проезд", "Жилая зона", "Жилая улица", "Дорожные работы"}:
        return limit, None
    lat, lon = point
    # М-11 идёт на северо-запад, М-4 через Новую Усмань идёт на юго-восток.
    m11 = road == "М-11" and 30.350 <= lon <= 37.061 and 56.12 <= lat <= 59.79
    m4 = road == "М-4" and 51.474 <= lat <= 51.663 and 39.29 <= lon <= 39.56
    if winter and (m11 or m4) and (limit is None or limit > 110):
        return 110, f"{road} · зима 2026/27"
    if limit is None and road == "М-12" and 37.95 <= lon <= 49.70 and 55.2 <= lat <= 56.2:
        return 110, "М-12 · оценка по трассе"
    return limit, None


def _identify_unnamed(sections):
    """Привязать непрерывный безымянный платный отрезок к его пункту оплаты."""
    group = []
    for index, section in enumerate([*sections, None]):
        if section and section["key"][0] == "Без названия" and section["key"][3] is True:
            group.append(section)
            continue
        if not group:
            continue
        points = [group[0]["origin"]]
        for part in group:
            points.extend(point for point, _ in part["pieces"])
        roads = crossing_roads(points)
        # Подъезд к распознанной развязке входит в тариф пары М-11.
        if (not roads and all(part["key"][1] == "Съезд" for part in group)
                and sum(part["distance_m"] for part in group) <= 4000):
            before = index - len(group) - 1
            previous = sections[before] if before >= 0 else None
            for neighbor, point in ((previous, points[0]), (section, points[-1])):
                if (neighbor and road_number({"road_name": neighbor["key"][0]}) == "М-11"
                        and m11_station(point) is not None):
                    roads.add("М-11")
        if len(roads) == 1:
            road, = roads
            for part in group:
                part["key"] = (road, *part["key"][1:])
        group = []


def road_sections(route, edges, *, day=None):
    """Сохраняем границы смены лимита, названия, класса и платности."""
    sections = []
    toll_lines = []
    corridors = list(matched_corridors(route))
    day = day or datetime.now(timezone(timedelta(hours=3))).date()
    winter = date(2026, 10, 26) <= day <= date(2027, 4, 11)
    paid_steps = {
        id(step) for road, _, steps in corridors
        if road in ("М-11", "М-12") for step in steps
    }
    for step in route["steps"]:
        road = road_number(step)
        points = step["geometry"]
        nodes = step["nodes"]
        distances = step["distances"]
        annotated = len(distances) == len(points) - 1 and sum(distances) > 0
        if not annotated:
            distances = [step["distance_km"] * 1000]
        scale = step["distance_km"] * 1000 / sum(distances)
        for i, length in enumerate(distances):
            if length <= 0:
                continue
            tags, limit = {}, None
            if annotated:
                tags, limit = edges.get((points[i], points[i + 1]), ({}, None))
            if annotated and len(nodes) == len(points):
                tags, limit = edges.get((nodes[i], nodes[i + 1]), (tags, limit))
            limit = limit or _limit(step["maxspeed"])
            source = "Карта" if limit else "Оценка по типу дороги"
            distance = length * scale
            classes = step["classes"]
            toll = "toll" in classes if classes is not None else None
            if not toll and tags.get("toll") in ("yes", "no"):
                toll = tags["toll"] == "yes"
            if toll is None and id(step) in paid_steps:
                toll = True
            road_type = tags.get("highway", "")
            kind = ROAD_TYPES.get(road_type, "Федеральная трасса" if road else "Дорога")
            if road_type.endswith("_link"):
                kind = "Съезд"
            elif not road_type and "motorway" in (classes or []):
                kind = "Автомагистраль"
            ref = tags.get("ref") or step["ref"]
            if annotated and road in {"М-4", "М-11", "М-12"}:
                middle = tuple((a + b) / 2 for a, b in zip(points[i], points[i + 1]))
                limit, road_source = _mainline_limit(road, middle, kind, limit, winter)
                source = road_source or source
            if limit is None:
                limit = _typical_speed(tags, kind, ref)
            name = tags.get("name") or step["road_name"]
            label = f"{ref} · {name}" if ref and ref != name else name
            key = (label, kind, limit, toll, source)
            if not sections or sections[-1]["key"] != key or sections[-1]["distance_m"] >= 10000:
                sections.append(dict(key=key, distance_m=0.0, pieces=[]))
            section = sections[-1]
            geometry = points[i:i + 2] if annotated else points
            if len(geometry) < 2:
                geometry = [route["coordinates"][0], route["coordinates"][-1]]
            section.setdefault("origin", geometry[0])
            section["distance_m"] += distance
            section["pieces"].append((geometry[-1], distance))
            if toll:
                if toll_lines and toll_lines[-1][-1] == geometry[0]:
                    toll_lines[-1].extend(geometry[1:])
                else:
                    toll_lines.append(geometry.copy())
    _identify_unnamed(sections)
    return sections, toll_lines


def section_profile(sections, overrides):
    """Сохраняем длину и постоянную скорость каждого ребра."""
    points = [sections[0]["origin"]]
    lengths, speeds = [], []
    for index, section in enumerate(sections):
        section["start"] = len(lengths)
        speed = overrides.get(index, section["key"][2])
        for end, distance in section["pieces"]:
            points.append(end)
            lengths.append(distance)
            speeds.append(speed)
        section["end"] = len(lengths)
    return points, lengths, speeds


def section_table(sections, profile, overrides):
    rows = []
    for index, section in enumerate(sections):
        label, kind, _, toll, source = section["key"]
        first = profile.iloc[section["start"]]
        last = profile.iloc[section["end"]]
        duration = last.time_min - first.time_min
        km = section["distance_m"] / 1000
        rows.append({
            "Участок": label, "От старта, км": first.dist_km, "Тип": kind, "Длина, км": km,
            "Скорость, км/ч": last.speed,
            "Источник": "Вручную" if index in overrides else source,
            "Расход, л/100 км": last.fuel,
            "Время, мин": duration,
            "Топливо, л": last.fuel_total - first.fuel_total,
            "Платный": {True: "Да", False: "Нет", None: "Нет данных"}[toll],
        })
    return rows
