"""Folium map with key-free OSM tiles and draggable route endpoints."""
from __future__ import annotations

import os

import folium
from branca.element import MacroElement, Template


def _route_color(index: int, dark: bool) -> str:
    """Routes are sorted by fuel use. Keep each rank stable as alternatives appear."""
    base = ("#35e59a", "#75acff", "#d68aff") if dark else ("#008665", "#2463eb", "#a432c9")
    if index < len(base):
        return base[index]

    # A golden-ratio step spreads successive hues across amber and cyan–magenta.
    # Skip green (best route) and red (tolls).
    offset = ((index - len(base)) * 0.61803398875) % 1
    hue = 30 + offset * 180
    if hue >= 65:
        hue += 115
    lightness = 65 if dark else 39
    if hue < 205:
        lightness = 57 if dark else 32
    return f"hsl({hue:.4f}, 88%, {lightness}%)"


class _MapEvents(MacroElement):
    """Send tagged events through streamlit-folium's last_clicked channel."""

    _template = Template(
        r"""{% macro script(this, kwargs) %}
        (function(map) {
            const lines = [{{ this.lines | join(', ') }}];
            const routes = {{ this.routes | tojson }};
            const dark = {{ this.dark | tojson }};
            const container = map.getContainer();
            container.dataset.revision = "{{ this.revision }}";
            if (dark) {
                map.getPane('tilePane').style.filter = 'invert(1) hue-rotate(180deg) brightness(.85) saturate(.65)';
                container.style.background = '#18212a';
            }

            const legend = L.control({position: 'topright'});
            const panel = L.DomUtil.create('div', 'leaflet-bar');
            panel.style.cssText = 'display:grid;padding:5px;border-radius:8px;max-width:195px;max-height:65vh;overflow-y:auto';
            panel.style.background = dark ? '#1b252e' : 'white';
            panel.style.color = dark ? '#edf4f7' : '#17211d';
            L.DomEvent.disableClickPropagation(panel);
            L.DomEvent.disableScrollPropagation(panel);
            legend.onAdd = () => panel;
            legend.addTo(map);

            function select(index, notify) {
                lines.forEach((line, i) => {
                    const active = i === index;
                    line.setStyle({weight: active ? 8 : 5, opacity: active ? 1 : .72});
                    const button = panel.children[i];
                    button.setAttribute('aria-pressed', String(active));
                    button.style.fontWeight = active ? 'bold' : 'normal';
                    button.style.background = active ? 'rgba(128,145,166,.22)' : 'transparent';
                    button.textContent = routes[i].name + (active ? '\n' + routes[i].summary : '');
                });
                lines[index].bringToFront();
                if (notify) {
                    const center = map.getCenter();
                    map.fire('click', {
                        latlng: {lat: center.lat, lng: center.lng, route_index: index},
                        originalEvent: {type: 'route-select'}
                    });
                }
            }
            lines.forEach((line, index) => {
                const button = L.DomUtil.create('button', '', panel);
                button.type = 'button';
                button.style.cssText = 'color:inherit;cursor:pointer;border:0;text-align:left;padding:6px;margin:2px;white-space:pre-line;font-size:13px';
                button.style.borderLeft = '5px solid ' + line.options.color;
                button.onclick = () => select(index, true);
                line.on('click', () => select(index, true));
            });
            if (lines.length) select({{ this.selected }}, false);
        })( {{ this.map_name }} );
        {{ this.start_marker }}.on('dragend', function(event) {
            {{ this.map_name }}.fire('click', {
                latlng: {
                    lat: event.target.getLatLng().lat,
                    lng: event.target.getLatLng().lng,
                    route_endpoint: 'Начало'
                },
                originalEvent: {type: 'route-start-drag'}
            });
        });
        {{ this.end_marker }}.on('dragend', function(event) {
            {{ this.map_name }}.fire('click', {
                latlng: {
                    lat: event.target.getLatLng().lat,
                    lng: event.target.getLatLng().lng,
                    route_endpoint: 'Конец'
                },
                originalEvent: {type: 'route-end-drag'}
            });
        });
        {% endmacro %}"""
    )

    def __init__(self, map_obj, start_marker, end_marker, lines, results, dark, revision, selected):
        self.lines = [line.get_name() for line in lines]
        self.routes = []
        for result in results:
            summary = f"{result['distance_km']:.1f} км · {result['fuel_l']:.2f} л"
            if "time_h" in result:
                minutes = round(result["time_h"] * 60)
                summary += f"\n{minutes // 60} ч {minutes % 60} мин"
                summary += f"\nТопливо · {result['fuel_cost_rub']:.0f} ₽"
                if result.get("toll_cost_rub") is not None:
                    prefix = "от " if result.get("partial_toll") else "≈ "
                    total = result["fuel_cost_rub"] + result["toll_cost_rub"]
                    summary += f"\nВсего · {prefix}{total:.0f} ₽"
            self.routes.append({"name": result["name"], "summary": summary})
        self.dark = dark
        self.revision = revision
        self.selected = selected
        super().__init__()
        self._name = "_MapEvents"
        self.map_name = map_obj.get_name()
        self.start_marker = start_marker.get_name()
        self.end_marker = end_marker.get_name()


def build_map(
    route_coordinates: list[list[tuple[float, float]]],
    results: list[dict],
    start: tuple[float, float] | None = None,
    end: tuple[float, float] | None = None,
    *,
    dark: bool = False,
    revision: int = 0,
    selected: int = 0,
) -> folium.Map:
    all_points = [point for line in route_coordinates for point in line]
    if start is None and all_points:
        start = all_points[0]
    if end is None and all_points:
        end = all_points[-1]
    center = start or (55.75, 37.62)

    # Standard OSM raster tiles: no provider API key is required.
    fmap = folium.Map(
        location=center,
        zoom_start=6,
        control_scale=True,
        tiles=None,
    )
    folium.TileLayer(
        tiles=os.getenv("OSM_TILE_URL", "https://tile.openstreetmap.org/{z}/{x}/{y}.png"),
        name="OpenStreetMap",
        attr='© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap contributors</a>',
        max_zoom=19,
        overlay=False,
        control=True,
    ).add_to(fmap)

    lines = []
    for index, (coordinates, result) in enumerate(zip(route_coordinates, results)):
        line = folium.PolyLine(
            coordinates,
            bubbling_mouse_events=False,
            color=_route_color(index, dark),
            weight=7 if index == selected else 4,
            opacity=0.95 if index == selected else 0.68,
            tooltip=(
                f"{result['name']}: {result['fuel_l']:.2f} л · "
                f"{result['distance_km']:.1f} км · "
                f"{result['avg_consumption_l_100km']:.1f} л/100 км"
            ),
        ).add_to(fmap)

        lines.append(line)
        for toll_segment in result.get("toll_segments", []):
            if len(toll_segment) >= 2:
                folium.PolyLine(
                    toll_segment,
                    color="#d62728",
                    weight=4,
                    interactive=False,
                    pane="markerPane",
                    opacity=0.95,
                    dash_array="8, 7",
                ).add_to(fmap)

    if start is not None:
        start_marker = folium.Marker(
            start,
            tooltip="Начало маршрута — перетащите маркер",
            popup="Начало маршрута",
            draggable=True,
            icon=folium.Icon(color="green", icon="play"),
        ).add_to(fmap)
    else:
        start_marker = None

    if end is not None:
        end_marker = folium.Marker(
            end,
            tooltip="Конец маршрута — перетащите маркер",
            popup="Конец маршрута",
            draggable=True,
            icon=folium.Icon(color="red", icon="flag"),
        ).add_to(fmap)
    else:
        end_marker = None

    if start_marker is not None and end_marker is not None:
        _MapEvents(
            fmap, start_marker, end_marker, lines, results, dark, revision, selected
        ).add_to(fmap)

    if all_points:
        bounds_points = all_points + ([start] if start else []) + ([end] if end else [])
        fmap.fit_bounds(bounds_points, padding=(40, 55))
    elif start and end:
        fmap.fit_bounds([start, end])

    return fmap
