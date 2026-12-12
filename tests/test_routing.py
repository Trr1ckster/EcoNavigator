from __future__ import annotations

import folium

from routing import osrm_client
from routing.osrm_client import _parse_route, get_route_alternatives
from visualization.map_view import build_map


def _route(coords, toll=False):
    # coords are (lat, lon), OSRM GeoJSON uses [lon, lat].
    geo = {"type": "LineString", "coordinates": [[lon, lat] for lat, lon in coords]}
    distance_m = 111_000
    step = {
        "distance": distance_m,
        "duration": 3600,
        "name": "Тестовая дорога",
        "geometry": geo,
        "intersections": [{"classes": ["toll"] if toll else []}],
    }
    return {
        "distance": distance_m,
        "duration": 3600,
        "geometry": geo,
        "legs": [{"steps": [step]}],
    }


def test_parse_route_recognizes_toll_classes_and_segments():
    result = _parse_route(
        _route([(50.0, 8.0), (50.0, 8.5)], toll=True), 1, False
    )
    assert result["toll_detected"] is True
    assert result["toll_metadata_available"] is True
    assert result["toll_distance_km"] == 111.0
    assert len(result["toll_segments"]) == 1


def test_parse_route_can_confirm_no_toll_when_classes_are_present():
    result = _parse_route(
        _route([(50.0, 8.0), (50.0, 8.5)], toll=False), 1, False
    )
    assert result["toll_detected"] is False
    assert result["toll_metadata_available"] is True
    assert result["toll_status"] == "Платные участки не обнаружены по данным OSM"


def test_route_search_tries_distinct_corridor_when_osrm_returns_one(monkeypatch):
    calls = []

    class FakeResponse:
        def __init__(self, data):
            self.data = data

        def raise_for_status(self):
            return None

        def json(self):
            return self.data

    def fake_get(url, params, timeout):
        calls.append((url, params.copy()))
        path = url.split("/driving/", 1)[1].split("?", 1)[0]
        points = [tuple(map(float, pair.split(","))) for pair in path.split(";")]
        # OSRM query points arrive as (lon, lat); convert back for the fixture.
        points_latlon = [(lat, lon) for lon, lat in points]
        if len(points_latlon) == 2:
            route = _route([points_latlon[0], points_latlon[1]])
        else:
            route = _route(points_latlon)
        return FakeResponse({"code": "Ok", "routes": [route]})

    monkeypatch.setattr(osrm_client.requests, "get", fake_get)
    results = get_route_alternatives((55.0, 37.0), (55.0, 38.0), min_routes=2, max_routes=3)

    assert len(results) >= 2
    assert results[1].get("generated_via_waypoint") is True
    assert len(calls) >= 2


def test_avoid_tolls_option_is_sent_to_osrm(monkeypatch):
    seen = {}

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {"code": "Ok", "routes": [_route([(55.0, 37.0), (55.0, 37.5)])]}

    def fake_get(url, params, timeout):
        seen.update(params)
        return FakeResponse()

    monkeypatch.setattr(osrm_client.requests, "get", fake_get)
    get_route_alternatives((55.0, 37.0), (55.0, 37.5), avoid_tolls=True, min_routes=1)
    assert seen.get("exclude") == "toll"


def test_route_search_rejects_foreign_endpoint_before_request(monkeypatch):
    import pytest

    def request(*args, **kwargs):
        pytest.fail("A foreign endpoint must be rejected before requesting a route")

    monkeypatch.setattr(osrm_client, "_request_routes", request)
    with pytest.raises(ValueError, match="в России"):
        get_route_alternatives((55.75, 37.62), (39.90, 116.40))


def test_routes_crossing_border_are_filtered_even_with_russian_endpoints(monkeypatch):
    from routing.russia import route_in_russia

    start, end = (55.75, 37.62), (55.0, 73.37)
    foreign = [start, (51.16, 71.47), end]
    domestic = [start, (57.15, 65.54), end]
    assert not route_in_russia(foreign)
    assert route_in_russia(domestic)
    monkeypatch.setattr(osrm_client, "_request_routes",
                        lambda *args, **kwargs: [_route(foreign), _route(domestic)])
    result, = get_route_alternatives(start, end, min_routes=1)
    assert result["coordinates"] == domestic


def test_map_uses_keyless_osm_tiles_and_draggable_markers():
    route = [(50.0, 8.0), (50.1, 8.1)]
    result = {
        "name": "Вариант 1",
        "fuel_l": 5.0,
        "distance_km": 20.0,
        "avg_consumption_l_100km": 8.0,
        "toll_segments": [],
    }
    fmap = build_map([route], [result], route[0], route[-1])
    html = fmap.get_root().render()
    assert "tile.openstreetmap.org" in html
    assert '"draggable": true' in html
    assert "route_endpoint: 'Начало'" in html
    assert "route_endpoint: 'Конец'" in html


def test_route_colors_stay_distinct_and_stable_in_both_themes():
    route = [(50.0, 8.0), (50.1, 8.1)]
    results = [
        dict(name=str(i), fuel_l=i + 1, distance_km=20, avg_consumption_l_100km=8)
        for i in range(10)
    ]
    for dark in (False, True):
        previous = []
        for count in (3, 5, 10):
            fmap = build_map([route] * count, results[:count], dark=dark, selected=count - 1)
            colors = [
                layer.options["color"]
                for layer in fmap._children.values()
                if isinstance(layer, folium.PolyLine)
            ]
            assert len(set(colors)) == count
            assert colors[:len(previous)] == previous
            assert colors[0] == ("#35e59a" if dark else "#008665")
            assert "#d62728" not in colors
            previous = colors
