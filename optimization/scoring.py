"""Расчёт времени и расхода по участкам пути."""
from routing.sections import road_sections, section_profile, section_table
from routing.route_sampling import sample_route_profile
from vehicle.physics_model import calculate_trip_profile


def evaluate_route(
    route: dict,
    vehicle,
    fuel_price_rub_l: float,
    sampled_coordinates: list[tuple[float, float]] | None = None,
    segment_distances_m: list[float] | None = None,
    road_data: dict | None = None,
    overrides: dict | None = None,
) -> dict:
    overrides = overrides or {}
    sections, toll_lines = road_sections(route, road_data or {}) if route.get("steps") else ([], [])
    speeds = None
    if sections:
        sampled_coordinates, segment_distances_m, speeds = section_profile(sections, overrides)
        toll_km = sum(s["distance_m"] for s in sections if s["key"][3]) / 1000
        known = all(s["key"][3] is not None for s in sections)
        route = dict(route, toll_segments=toll_lines, toll_distance_km=toll_km,
                     toll_detected=toll_km > 0, toll_metadata_available=known)
    elif sampled_coordinates is None:
        sampled_coordinates, segment_distances_m = sample_route_profile(route["coordinates"])
    profile, simulation = calculate_trip_profile(
        sampled_coordinates, vehicle, segment_distances_m, speeds
    )
    fuel_cost = simulation["fuel_l"] * fuel_price_rub_l
    unknown_km = sum(s["distance_m"] for s in sections if s["key"][3] is None) / 1000
    if route.get("toll_detected"):
        toll_status = f"Распознано платных участков на {route['toll_distance_km']:.1f} км"
    elif route.get("toll_metadata_available"):
        toll_status = "Платные участки не обнаружены"
    else:
        toll_status = "Данные о платных участках неполные"

    return {
        **route,
        **simulation,
        "profile": profile,
        "sections": section_table(sections, profile, overrides),
        "overrides": overrides,
        "sampled_coordinates": sampled_coordinates,
        "fuel_cost_rub": fuel_cost,
        "toll_status": toll_status,
        "unknown_toll_km": unknown_km,
        "toll_items": {},
        "toll_cost_rub": None,
        "total_cost_rub": None,
        "simulation_time_h": simulation["time_h"],
    }
