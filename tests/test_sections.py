import pytest

from optimization.scoring import evaluate_route
from routing.osrm_client import _parse_route
from routing.sections import way_index
from routing.tolls import M4, apply_quote, cheapest_trip, quote, suggested_sections
from routing.valhalla import matched_attributes
from vehicle.vehicle_model import VehicleModel
from vehicle.physics_model import fuel_l100km


def _street():
    geometry = {"coordinates": [[37.0, 55], [37.01, 55], [37.02, 55], [37.03, 55]]}
    step = {"geometry": geometry, "name": "Улица", "distance": 3000, "duration": 150}
    annotation = {"nodes": [1, 2, 3, 4], "distance": [1000] * 3, "duration": [50] * 3}
    return _parse_route({
        **step, "legs": [{"steps": [step], "annotation": annotation}]
    }, 1, False)


def test_limits_follow_direction_and_totals_match():
    edges = way_index([
        {"nodes": [1, 2], "tags": {"maxspeed": "90"}},
        {"nodes": [3, 2], "tags": {"maxspeed:backward": "20", "maxspeed:forward": "60", "toll": "yes"}},
        {"nodes": [3, 4], "tags": {"maxspeed": "130"}},
    ])
    result = evaluate_route(_street(), VehicleModel(), 65, road_data=edges)
    rows = result["sections"]
    assert [row["Скорость, км/ч"] for row in rows] == [90, 20, 130]
    assert result["profile"].speed.max() == 130
    assert result["toll_distance_km"] == 1
    assert sum(row["Время, мин"] for row in rows) == pytest.approx(result["time_h"] * 60)
    assert sum(row["Топливо, л"] for row in rows) == pytest.approx(result["fuel_l"])
    assert result["time_h"] > result["duration_h"]


def test_estimate_is_distinct_from_limit_and_manual_value_recalculates():
    route = _street()
    result = evaluate_route(route, VehicleModel(), 65)
    assert result["sections"][0]["Источник"] == "Оценка по типу дороги"
    assert result["sections"][0]["Скорость, км/ч"] == 60
    assert result["time_h"] == pytest.approx(3 / 60)
    route["duration_h"] = 0.5
    assert evaluate_route(route, VehicleModel(), 65)["fuel_l"] == result["fuel_l"]
    slow = evaluate_route(route, VehicleModel(), 65, overrides={0: 30})
    assert slow["time_h"] == pytest.approx(0.1)
    assert slow["fuel_l"] != result["fuel_l"]


def test_city_highway_and_roadworks_use_each_limit():
    limits = [60, 90, 130, 40, 60]
    steps = [
        dict(name=name, distance=km * 1000, duration=km * 45, maxspeed=limit,
             geometry={"coordinates": [[37 + i, 55], [38 + i, 55]]})
        for i, (name, km, limit) in enumerate(zip(
            ["Город", "Загородная дорога", "Автомагистраль", "Ремонт", "Посёлок"],
            [10, 40, 100, 5, 15], limits
        ))
    ]
    route = _parse_route({
        "geometry": {"coordinates": [[37, 55], [42, 55]]},
        "legs": [{"steps": steps}],
    }, 1, False)
    result = evaluate_route(route, VehicleModel(), 65)
    assert [row["Скорость, км/ч"] for row in result["sections"]] == pytest.approx(limits)
    assert result["distance_km"] == pytest.approx(170)
    rates = fuel_l100km(limits, VehicleModel())
    assert [row["Расход, л/100 км"] for row in result["sections"]] == pytest.approx(rates)
    assert result["fuel_l"] == pytest.approx(sum(d * q / 100 for d, q in zip([10, 40, 100, 5, 15], rates)))
    assert result["time_h"] == pytest.approx(sum(km / speed for km, speed in zip(
        [10, 40, 100, 5, 15], limits
    )))


def test_tariffs_and_unknown_price():
    empty = (None, None)
    assert sum(quote("weekday", list(M4), empty, empty).values()) == 5040
    assert sum(quote("weekend", list(M4), empty, empty).values()) == 6090
    assert sum(quote("weekday", [], empty, ("Ивановское (P241)", "Москва")).values()) == 5250
    with pytest.raises(ValueError):
        quote("weekday", [], ("км 58", None), empty)
    route = _street()
    apply_quote(route, "weekday", suggested_sections(route))
    assert route["total_cost_rub"] is None


def test_main_m11_and_short_connector():
    route = {"steps": [
        {"ref": "М-11", "distance_km": 666.8, "geometry": [(55.878, 37.489), (59.774, 30.361)]},
        {"ref": "М-11", "distance_km": 3.1, "geometry": [(59.776, 30.359), (59.802, 30.338)]},
    ], "fuel_cost_rub": 1000}
    choices = suggested_sections(route)
    apply_quote(route, "weekday", choices)
    assert route["toll_cost_rub"] == 3900 + 1130
    apply_quote(route, "weekend", choices)
    assert route["toll_cost_rub"] == 4200 + 1260
    assert not route["partial_toll"] and route["total_cost_rub"] == 6460
    free = {"fuel_cost_rub": 4000, "total_cost_rub": 4000}
    assert cheapest_trip([route, free]) is free
    route["steps"].pop(0)
    assert suggested_sections(route)["m11"] == (None, None)


def test_longer_route_can_save_fuel_and_win_even_after_tolls():
    def drive(distance, speed):
        route = _street()
        route["steps"][0].update(distance_km=distance, maxspeed=speed)
        return evaluate_route(route, VehicleModel(), 65)

    fast = drive(300, 130)
    longer = drive(320, 60)
    assert longer["fuel_l"] < fast["fuel_l"]
    assert longer["time_h"] > fast["time_h"]
    fast["toll_metadata_available"] = True
    apply_quote(fast, "weekday", suggested_sections(fast))
    choices = suggested_sections(longer)
    choices["m4_sections"] = ["21–93 км"]
    apply_quote(longer, "weekday", choices)
    assert cheapest_trip([fast, longer]) is longer
    choices["m4_sections"] = list(M4)
    apply_quote(longer, "weekday", choices)
    assert cheapest_trip([fast, longer]) is fast
    longer["total_cost_rub"] = longer["toll_cost_rub"] = None
    assert cheapest_trip([fast, longer]) is None


def test_trace_uses_outgoing_limit_and_ignores_bad_matches():
    points = [(55, 37), (55, 37.01), (55, 37.02)]
    response = {
        "edges": [{"speed_limit": 60}, {"speed_limit": 90, "toll": True}],
        "matched_points": [
            {"edge_index": 0, "distance_along_edge": 1, "distance_from_trace_point": 0},
            {"edge_index": 1, "distance_along_edge": 0.5, "distance_from_trace_point": 1},
            {"edge_index": 1, "distance_along_edge": 1, "distance_from_trace_point": 100},
        ],
    }
    mapped = matched_attributes(points, response)
    tags, limit = mapped[points[0], points[1]]
    assert limit == 90 and tags["toll"] == "yes"
    assert (points[1], points[2]) not in mapped


def test_implicit_limits_and_road_class_estimates_change_the_profile():
    edges = way_index([
        {"nodes": [1, 2], "tags": {"maxspeed": "RU:urban", "highway": "primary"}},
        {"nodes": [2, 3], "tags": {"highway": "trunk"}},
        {"nodes": [3, 4], "tags": {"highway": "motorway"}},
    ])
    result = evaluate_route(_street(), VehicleModel(), 65, road_data=edges)
    assert result["profile"].speed.tolist() == [60, 60, 90, 110]
    assert [row["Скорость, км/ч"] for row in result["sections"]] == [60, 90, 110]
    assert result["sections"][0]["Источник"] == "Карта"
    assert result["sections"][2]["Источник"] == "Оценка по типу дороги"
    assert result["time_h"] == pytest.approx(1 / 60 + 1 / 90 + 1 / 110)
