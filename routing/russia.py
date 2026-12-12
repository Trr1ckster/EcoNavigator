"""Проверка точек и линий по локальной границе geoBoundaries RUS ADM0."""
from functools import lru_cache
import gzip
import json
from pathlib import Path

from shapely import LineString, Point, box, make_valid, prepare
from shapely.geometry import shape


@lru_cache(maxsize=1)
def _boundary():
    with gzip.open(Path(__file__).with_name("russia.geojson.gz"), "rt", encoding="utf-8") as file:
        geometry = shape(json.load(file)["features"][0]["geometry"])
    if not geometry.is_valid:
        geometry = make_valid(geometry)
    # На сушу из набора не попадает мост Де-Фриз — Седанка через Амурский залив.
    geometry = geometry.union(box(131.962, 43.226, 131.970, 43.260))
    prepare(geometry)
    return geometry


def point_in_russia(point):
    lat, lon = point
    return _boundary().covers(Point(lon, lat))


def route_in_russia(points):
    if len(points) < 2:
        return False
    # GeoJSON splits polygons at the antimeridian. Split crossing edges there as well.
    lat, lon = points[0]
    part = [(lon, lat)]
    segments = []
    for next_lat, next_lon in points[1:]:
        if abs(next_lon - lon) > 180:
            edge = 180 if lon > 0 else -180
            unwrapped_lon = next_lon + 2 * edge
            crossing_lat = lat if unwrapped_lon == lon else (
                lat + (next_lat - lat) * (edge - lon) / (unwrapped_lon - lon)
            )
            part.append((edge, crossing_lat))
            segments.append(part)
            part = [(-edge, crossing_lat)]
        part.append((next_lon, next_lat))
        lat, lon = next_lat, next_lon
    segments.append(part)
    boundary = _boundary()
    return all(boundary.covers(LineString(segment)) for segment in segments)
