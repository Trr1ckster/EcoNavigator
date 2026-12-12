from datetime import date

import pytest

from routing import osrm_client
from routing.tolls import GATES, M4, M11, NORTHWEST, apply_quote, quote, suggested_sections


def test_osrm_exclusion_not_supported(monkeypatch):
    def rejected(points, avoid_tolls, alternatives):
        assert avoid_tolls
        raise RuntimeError("InvalidOptions")

    geo = {"coordinates": [[37, 55], [37.02, 55]]}

    def raw(classes):
        step = dict(distance=1500, geometry=geo, classes=classes)
        return dict(step, legs=[{"steps": [step]}])

    monkeypatch.setattr(osrm_client, "_request_routes", rejected)
    monkeypatch.setattr(osrm_client, "prefer_free", lambda a, b, n: [raw(["toll"]), raw(None)])
    result, = osrm_client.get_route_alternatives((55, 37), (55, 37.02), avoid_tolls=True)
    assert not result["avoid_tolls_requested"]
    assert not result["toll_detected"]
    assert not result["toll_metadata_available"]


def test_same_origin_rejected():
    with pytest.raises(ValueError, match="совпадают"):
        osrm_client.get_route_alternatives((55, 37), (55, 37))


@pytest.mark.parametrize("reverse,head", [(False, 1500), (True, 1260)])
def test_moscow_tver_friday(reverse, head):
    points = [(55.878154, 37.488657), (56.827, 36.186)]
    if reverse:
        points.reverse()
    route = {"steps": [{"ref": "М-11", "geometry": points, "distance_km": 145.3}]}
    choices = suggested_sections(route)
    a, b = choices["m11"]
    assert {a, b} == {"км 58", "км 159"}
    fees = quote("weekend", day=date(2026, 12, 11), **choices)
    assert sum(fees.values()) == head + int(M11["weekend", a][b])


def crossing(lat, lon):
    return [(lat - .002, lon), (lat + .002, lon)]


@pytest.mark.parametrize("lat,lon,expected", [
    (55.168346, 37.919022, 310),
    (55.716182, 38.071933, 176),
    (56.071275, 37.181975, 42),
    (55.727269, 37.431212, 790),
    (54.580639, 39.818558, 45),
])
def test_partial_route_both_directions(lat, lon, expected):
    for direction in (1, -1):
        route = {"steps": [], "coordinates": crossing(lat, lon)[::direction], "fuel_cost_rub": 80}
        apply_quote(route, "weekday", suggested_sections(route))
        assert route["total_cost_rub"] == 80 + expected


def test_two_gates_one_m4_charge_and_unpriced_extra():
    points = crossing(52.430047, 38.824386) + crossing(52.125506, 39.194927)
    route = {"steps": [], "coordinates": points, "fuel_cost_rub": 80,
             "sections": [{"Участок": "Другая дорога", "Платный": "Да"}]}
    apply_quote(route, "weekday", suggested_sections(route))
    assert route["toll_cost_rub"] == 230
    assert route["partial_toll"] and route["total_cost_rub"] is None


def test_unmatched_m11_is_not_free():
    points = [(56.54, 36.7), (56.57, 36.6)]
    route = {"steps": [{"ref": "М-11", "geometry": points, "distance_km": 8}],
             "toll_metadata_available": True, "fuel_cost_rub": 40}
    apply_quote(route, "weekday", suggested_sections(route))
    assert route["toll_cost_rub"] is None


def test_catalog_prices_and_distinct_gates():
    assert len(NORTHWEST) == 42
    assert all(int(row[key]) > 0 for row in NORTHWEST.values()
               for key in ("weekday", "friday", "saturday", "sunday", "night"))
    assert len(M4) == 17
    for row in GATES:
        route = {"steps": [], "coordinates": crossing(float(row["lat"]), float(row["lon"]))}
        for period in ("weekday", "weekend"):
            fees = quote(period, **suggested_sections(route))
            assert len(fees) == 1 and sum(fees.values()) > 0, row
