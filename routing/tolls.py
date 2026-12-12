"""Справочник разового проезда для I категории. Срез 2026 года."""
import csv
from datetime import date
from pathlib import Path
import re

import numpy as np
from routing.osrm_client import _haversine_km

DATA = Path(__file__).with_name("tariffs")


def _rows(filename):
    with (DATA / filename).open(encoding="utf-8", newline="") as source:
        return list(csv.DictReader(source))


M4 = {row["section"]: row for row in _rows("m4.csv")}
M11 = {(row["period"], row["entry"]): row for row in _rows("m11.csv")}
M12 = {row["exit"]: int(row["from_moscow_rub"]) for row in _rows("m12.csv")}


CKAD = {row["exit"]: int(row["from_m10_rub"]) for row in _rows("ckad.csv")}
GATES = _rows("gates.csv")
M4_EXITS = _rows("m4_exits.csv")
SPECIAL = {(r["road"], r["section"]): r for r in _rows("special.csv")}
POINTS = {int(r["km"]): (float(r["lat"]), float(r["lon"])) for r in _rows("m11_points.csv")}
NORTHWEST = {(r["entry"], r["exit"]): r for r in _rows("m11_northwest.csv")}
EXITS = {15: "Москва", 24: "Шереметьево-2", 29: "Шереметьево-1", 37: "Зеленоград",
         49: "ЦКАД", 51: "ММК (А107)", 58: "Солнечногорск"}


def tariff_period(day: date):
    holidays = {(1, d) for d in range(1, 9)} | {(2, 23), (3, 8), (5, 1), (5, 9), (6, 12), (11, 4)}
    special_dates = {
        "2026-03-09", "2026-04-30", "2026-05-11", "2026-06-11", "2026-11-03",
        "2026-12-30", "2026-12-31", "2027-02-22", "2027-03-07",
    }
    if day.weekday() >= 4 or (day.month, day.day) in holidays or day.isoformat() in special_dates:
        return "weekend"
    return "weekday"


# Контрольные точки на основном ходе по геометрии OSRM, расстояния в км.
# Применяем сетку только при совпадении обоих концов и длины проезда.
CORRIDORS = {
    "М-4": ((55.57183, 37.69168), (45.18247, 39.11437), 1273),
    "М-11": ((55.87815, 37.48866), (59.77392, 30.36120), 667),
    "М-12": ((55.71145, 37.95733), (55.53260, 48.71057), 741),
}


def road_number(step):
    text = f"{step.get('ref', '')} {step.get('road_name', '')}"
    aliases = {
        "Рязань": ("рязанский путепровод", "путепровод у соколовки"),
        "МСД": ("северо-восточная хорда", "юго-восточная хорда", "московский скоростной диаметр", "мсд"),
        "Обход Хабаровска": ("обход г. хабаровска", "обход хабаровска"),
        "ЦКАД": ("цкад", "центральная кольцевая", "а-113", "a-113"),
        "Обход Одинцова": ("обход одинцова", "обход г. одинцово", "обход одинцово"),
        "ЗСД": ("зсд", "западный скоростной диаметр"),
        "Камбарка": ("камбарка", "через каму", "через буй"),
        "Мытищинская хорда": ("мытищинская хорда", "виноградово - болтино"),
        "Проспект Багратиона": ("проспект багратиона",),
        "Обход Тольятти": ("обход тольятти",),
        "Восточный выезд из Уфы": ("восточный выезд из уфы",),
    }
    for road, names in aliases.items():
        if any(name in text.lower() for name in names):
            return road
    regional = re.search(r"58[КK]-(333|306|284|202)\b", text, re.I)
    if regional:
        return f"58К-{regional[1]}"
    match = re.search(r"\b[МM][\s‑–-]*(1|3|4|11|12)\b", text, re.I)
    if match:
        return f"М-{match[1]}"
    if re.search(r"\b[АA][\s‑–-]*289\b", text, re.I):
        return "А-289"
    return None


def matched_corridors(route):
    for road, (start, end, distance) in CORRIDORS.items():
        steps = [s for s in route["steps"] if road_number(s) == road and s.get("geometry")]
        if not steps:
            continue
        reverse = _haversine_km(steps[0]["geometry"][0], end) < _haversine_km(steps[0]["geometry"][0], start)
        origin, destination = (end, start) if reverse else (start, end)
        first = min(range(len(steps)), key=lambda i: _haversine_km(steps[i]["geometry"][0], origin))
        last = min(range(len(steps)), key=lambda i: _haversine_km(steps[i]["geometry"][-1], destination))
        if _haversine_km(steps[first]["geometry"][0], origin) > 2:
            continue
        if _haversine_km(steps[last]["geometry"][-1], destination) > 2:
            continue
        if abs(sum(s["distance_km"] for s in steps[first:last + 1]) - distance) > 5:
            continue
        yield road, reverse, steps[first:last + 1]


def _crossings(route):
    """Расстояние до отрезка, включая встречную полосу. Не соединяем разрывы."""
    points = np.asarray(route.get("coordinates", []), dtype=float)
    if len(points) < 2:
        return
    start, end = points[:-1], points[1:]
    low, high = np.minimum(start, end), np.maximum(start, end)
    for gate in GATES:
        lat, lon = float(gate["lat"]), float(gate["lon"])
        mask = ((low[:, 0] <= lat + .001) & (high[:, 0] >= lat - .001) &
                (low[:, 1] <= lon + .002) & (high[:, 1] >= lon - .002))
        if not mask.any():
            continue
        scale = np.array([111., 111. * np.cos(np.radians(lat))])
        a = (start[mask] - (lat, lon)) * scale
        delta = (end[mask] - start[mask]) * scale
        squared = (delta * delta).sum(axis=1)
        t = np.clip(-(a * delta).sum(axis=1) / np.maximum(squared, 1e-12), 0, 1)
        distance = np.linalg.norm(a + t[:, None] * delta, axis=1)
        if ((distance < .085) & (squared < 9)).any():
            yield gate


def crossing_roads(points):
    return {row["road"] for row in _crossings({"coordinates": points})}


def m11_station(point):
    km = min(POINTS, key=lambda k: _haversine_km(point, POINTS[k]))
    if _haversine_km(point, POINTS[km]) <= 3.5:
        return km
    if _haversine_km(point, (55.999, 37.240)) < 1:
        return 37
    if _haversine_km(point, (59.806, 30.334)) < 2:
        return 679


def _m11_trips(route):
    # Не объединяем два проезда, если между ними был съезд с трассы.
    group = []
    for step in [*route["steps"], {}]:
        if road_number(step) == "М-11" and step.get("geometry"):
            group.append(step)
        elif group:
            a = m11_station(group[0]["geometry"][0])
            b = m11_station(group[-1]["geometry"][-1])
            length = sum(s["distance_km"] for s in group)
            if a and b and a != b and abs(abs(b - a) - length) < 11:
                yield a, b
            elif length > 5 and not (a == b == 679):
                yield None, None
            group = []


def suggested_sections(route):
    choices = {"m4_sections": [], "m11": (None, None), "m12": (None, None),
               "gates": {}, "northwest": [], "more_m11": [], "incomplete": False}
    gates = choices["gates"]
    for row in _crossings(route):
        road, label = row["road"], row["section"]
        if road == "М-4" and label in M4:
            if label not in choices["m4_sections"]:
                choices["m4_sections"].append(label)
        elif row["weekday"]:
            gates[road + " · " + label] = row
        else:
            grid = CKAD if road == "ЦКАД" else M12
            a, b = label.split(" — ")
            price = abs(grid[b] - grid[a])
            gates[road + " · " + label] = dict(weekday=price, weekend=price)
    # Боковые ПВП М-4 заменяют основной тариф только при въезде или съезде.
    steps = route["steps"]
    for index, step in enumerate(steps):
        if road_number(step) != "М-4" or step["distance_km"] < 1 or not step.get("geometry"):
            continue
        for offset, point in [(-1, step["geometry"][0]), (1, step["geometry"][-1])]:
            neighbor = index + offset
            if not 0 <= neighbor < len(steps) or road_number(steps[neighbor]) == "М-4":
                continue
            for row in M4_EXITS:
                if row["main"] in choices["m4_sections"]:
                    continue
                if _haversine_km(point, (float(row["lat"]), float(row["lon"]))) < 1.5:
                    gates["М-4 · " + row["section"]] = row
    if sum(k.startswith("Обход Тольятти · ") for k in gates) == 2:
        gates = choices["gates"] = {k: v for k, v in gates.items() if not k.startswith("Обход Тольятти · ")}
        gates["Обход Тольятти · Троицкое — Зеленовка"] = SPECIAL["Обход Тольятти", "Троицкое — Зеленовка"]
    roads = {road_number(step) for step in route["steps"] if step["distance_km"] >= 0.1}

    def special(road, section):
        gates[f"{road} · {section}"] = SPECIAL[road, section]

    if "Обход Хабаровска" in roads:
        length = sum(s["distance_km"] for s in route["steps"] if road_number(s) == "Обход Хабаровска")
        if 26 <= length < 30 and any(p[0] > 48.49 for p in route.get("coordinates", [])) and any(
                p[0] < 48.36 for p in route.get("coordinates", [])):
            special("Обход Хабаровска", "Полный проезд")
        else:
            choices["incomplete"] = True
    if any(road_number(s) == "А-289" and any(37.30 < lon < 37.54 and 45.0 < lat < 45.3
            for lat, lon in s.get("geometry", [])) for s in route["steps"]):
        special("А-289", "Варениковская — Темрюк")
    if any("пулково" in s.get("road_name", "").lower() and road_number(s) == "М-11"
           and s["distance_km"] > 0.5 for s in route["steps"]):
        special("М-11", "Проезд к Пулково через рамку и прилегающий участок")
    if "МСД" in roads or any("МСД" == road_number({"road_name": row["Участок"]})
                             for row in route.get("sections", []) if row["Платный"] == "Да"):
        choices["msd"] = True
        # В полдень местный проезд бесплатен. Транзит зависит от истории и регистрации.
        coords = route.get("coordinates", [])
        if coords and any(_haversine_km(point, (55.752, 37.618)) < 15
                          for point in (coords[0], coords[-1])):
            special("МСД", "Местный проезд вне часов пик")
        else:
            choices["incomplete"] = True
    for a, b in _m11_trips(route):
        if not a:
            choices["incomplete"] = True
            continue
        if min(a, b) < 58:
            choices["northwest"].append((EXITS[min(a, 58)], EXITS[min(b, 58)]))
        if max(a, b) > 58:
            pair = (f"км {max(a, 58)}", f"км {max(b, 58)}")
            if choices["m11"][0]:
                choices["more_m11"].append(pair)
            else:
                choices["m11"] = pair
    for road, reverse, _ in matched_corridors(route):
        if road == "М-4" and not choices["m4_sections"]:
            choices["m4_sections"] = list(M4)
        if road == "М-12" and not any(k.startswith("М-12 · ") for k in gates):
            pair = ("Москва", "Ивановское (P241)")
            choices["m12"] = pair[::-1] if reverse else pair
    return choices


def quote(period, m4_sections, m11, m12, *, gates=None, northwest=(), more_m11=(),
          incomplete=False, msd=False, day=None):
    items = {key: int(row[period]) for key, row in (gates or {}).items()}
    column = "weekday"
    if period == "weekend":
        column = {4: "friday", 5: "saturday"}.get(day.weekday() if day else 6, "sunday")
    for entry, end in northwest:
        key = f"М-11 · {entry} → {end}"
        items[key] = items.get(key, 0) + int(NORTHWEST[entry, end][column])
    for section in m4_sections:
        items[f"М-4 · {section}"] = int(M4[section][period])
    for road, (entry, exit_point) in [("М-11", m11), ("М-12", m12), *(("М-11", pair) for pair in more_m11)]:
        if not entry and not exit_point:
            continue
        if not entry or not exit_point or entry == exit_point:
            raise ValueError(f"{road} — укажите разные пункты въезда и выезда.")
        if road == "М-11":
            amount = int(M11[period, entry][exit_point])
        else:
            # В сетке М-12 разность накопленных тарифов совпадает со ставкой пары.
            amount = abs(M12[exit_point] - M12[entry])
        key = f"{road} · {entry} → {exit_point}"
        items[key] = items.get(key, 0) + amount
    return items


def apply_quote(result, period, choices, day=None):
    items = quote(period, day=day, **choices)
    if items and not result.get("toll_detected") and sum(items.values()):
        result["toll_status"] = "Платный проезд определён по геометрии маршрута."
    result["toll_items"] = items
    amount = sum(items.values()) if items else None
    result["estimated_free"] = False
    # Неизвестный тариф не превращается в нулевую плату.
    if choices.get("incomplete"):
        result["toll_status"] = "Для части пути не удалось определить тариф."
    if not items and not result.get("toll_detected") and not choices.get("incomplete"):
        if result.get("toll_metadata_available") or result.get("avoid_tolls_requested"):
            amount = 0
        elif (0 < result.get("unknown_toll_km", 0) <= min(0.1, result["distance_km"] * 0.001)
              and not any(road_number(step) for step in result["steps"])):
            # Небольшие разрывы при привязке съездов помечаем как оценку.
            result["estimated_free"] = True
            amount = 0
    covered = {label.split(" · ")[0] for label in items}

    def unpriced(row):
        if row["Платный"] != "Да":
            return False
        road = road_number({"road_name": row["Участок"]})
        return road not in covered and row["Участок"] not in covered

    missing = {row["Участок"] for row in result.get("sections", []) if unpriced(row)}
    result["unpriced_roads"] = sorted(missing)
    result["fee_label"] = "Нет тарифа" if (
        result.get("toll_detected") or choices.get("incomplete") or missing
    ) else "Нет данных о платности"
    if missing and not items:
        amount = None
        result["estimated_free"] = False
    partial = bool(items) and (choices.get("incomplete", False) or bool(missing))
    result["toll_cost_rub"] = amount
    result["partial_toll"] = partial
    result["total_cost_rub"] = (
        result["fuel_cost_rub"] + amount if amount is not None and not partial else None
    )


def comparison_choice(results):
    """Сравниваем только суммы, включающие все известные обязательные платежи."""
    best = cheapest_trip(results)
    if best is not None:
        return best, "total"
    complete = [r for r in results if r["total_cost_rub"] is not None]
    if not complete:
        return None, "unknown"
    return min(complete, key=lambda r: r["total_cost_rub"]), "priced"


def cheapest_trip(results):
    priced = [r for r in results if r["total_cost_rub"] is not None]
    if not priced:
        return None
    best = min(priced, key=lambda r: r["total_cost_rub"])
    # Частичная цена задаёт нижнюю границу. Если она уже выше, победитель известен.
    for route in results:
        if route["total_cost_rub"] is not None:
            continue
        minimum = route["fuel_cost_rub"] + (route["toll_cost_rub"] or 0)
        if minimum < best["total_cost_rub"]:
            return None
    return best
