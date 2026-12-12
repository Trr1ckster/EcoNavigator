from datetime import date

import pytest

from routing.sections import road_sections
from routing.tolls import apply_quote, comparison_choice, suggested_sections


def step(road, a, b, limit=None, distance=1):
    return dict(ref=road, road_name=road or "Без названия", geometry=[a, b],
                distance_km=distance, distances=[distance * 1000], nodes=[],
                classes=["toll"], maxspeed=limit)


@pytest.mark.parametrize("road,a,b", [
    ("М-11", (56.82, 36.19), (56.83, 36.18)),
    ("М-4", (51.55, 39.48), (51.54, 39.49)),
])
@pytest.mark.parametrize("reverse", [False, True])
def test_seasonal_cap_on_partial_drive(road, a, b, reverse):
    if reverse:
        a, b = b, a
    route = {"steps": [step(road, a, b, 130)]}
    for day, expected in [(date(2026, 10, 25), 130), (date(2026, 10, 26), 110),
                          (date(2027, 4, 11), 110), (date(2027, 4, 12), 130)]:
        assert road_sections(route, {}, day=day)[0][0]["key"][2] == expected
    winter = date(2026, 12, 11)
    for tags, speed in [({"highway": "trunk"}, 70), ({"highway": "motorway_link"}, 40)]:
        assert road_sections(route, {(a, b): (tags, speed)}, day=winter)[0][0]["key"][2] == speed


def test_m12_mainline_only():
    a, b = (55.82, 38.48), (55.82, 38.49)
    route = {"steps": [step("М-12", a, b)]}
    for kind, limit, expected in [("trunk", None, 110), ("trunk", 80, 80),
                                  ("trunk_link", None, 60), ("residential", None, 60)]:
        sections, _ = road_sections(route, {(a, b): ({"highway": kind}, limit)})
        assert sections[0]["key"][2] == expected


def test_unnamed_m4_plaza_not_counted_as_another_charge():
    a, b = (53.879906, 38.049065), (53.876095, 38.04747)
    route = {"steps": [step("", a, b)], "coordinates": [a, b], "fuel_cost_rub": 200}
    sections, _ = road_sections(route, {})
    assert sections[0]["key"][0] == "М-4"
    route["sections"] = [{"Участок": sections[0]["key"][0], "Платный": "Да"}]
    apply_quote(route, "weekday", suggested_sections(route))
    assert route["total_cost_rub"] == 460 and not route["partial_toll"]


def test_tver_entry_ramp_belongs_to_m11():
    a, b, c = (56.949041, 35.512128), (56.960088, 35.482146), (56.97, 35.46)
    route = {"steps": [step("", a, b, distance=2.4), step("М-11", b, c)]}
    rows, _ = road_sections(route, {(a, b): ({"highway": "motorway_link"}, 40)})
    assert rows[0]["key"][:3] == ("М-11", "Съезд", 40)


def test_comparison_never_calls_an_unknown_charge_free():
    unknown = dict(fuel_cost_rub=80, toll_cost_rub=None, total_cost_rub=None)
    known = dict(fuel_cost_rub=100, toll_cost_rub=0, total_cost_rub=100)
    assert comparison_choice([unknown, known]) == (known, "priced")
    assert comparison_choice([unknown, dict(unknown, toll_cost_rub=10)]) == (None, "unknown")
    assert comparison_choice([unknown, known, dict(known, total_cost_rub=200)]) == (known, "priced")
    assert comparison_choice([dict(unknown, toll_cost_rub=50), known]) == (known, "total")


def test_faster_and_cheaper_can_be_different_or_same():
    paid = dict(time_h=1, fuel_cost_rub=400, toll_cost_rub=300, total_cost_rub=700)
    free = dict(time_h=2, fuel_cost_rub=600, toll_cost_rub=0, total_cost_rub=600)
    routes = [paid, free]
    assert min(routes, key=lambda r: r["time_h"]) is paid
    assert comparison_choice(routes) == (free, "total")
    paid.update(toll_cost_rub=100, total_cost_rub=500)
    assert comparison_choice(routes) == (paid, "total")
