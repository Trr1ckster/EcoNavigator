"""EcoNavigator — сравнение автомобильных маршрутов по расходу топлива."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pandas as pd
import streamlit as st
from streamlit_folium import st_folium

from optimization.scoring import evaluate_route
from preferences import load_preferences, save_preferences
from routing.geocoder import CITIES, geocode_city
from routing.osrm_client import get_route_alternatives
from routing.sections import load_road_data
from routing.tolls import apply_quote, comparison_choice, suggested_sections, tariff_period
from vehicle.vehicle_model import VehicleModel
from visualization.charts import fuel_chart, speed_chart
from visualization.map_view import build_map


st.set_page_config(page_title="EcoNavigator", page_icon="🚗", layout="wide")
st.title("EcoNavigator")


class NoFreeRoute(RuntimeError):
    """Сервисы вернули только платные варианты или не нашли проезжаемый путь."""


def _handle_route_map_change() -> None:
    """Only explicit marker drags and route selections carry a payload."""
    state = st.session_state
    event = (state.get("route_editor_map") or {}).get("last_clicked") or {}
    index = event.get("route_index")
    if isinstance(index, int) and 0 <= index < len(state.get("route_results", [])):
        state.selected_route = index
        return

    endpoint = event.get("route_endpoint")
    if endpoint not in ("Начало", "Конец"):
        return
    lat, lon = float(event["lat"]), float(event["lng"])
    if -90 <= lat <= 90 and -180 <= lon <= 180:
        state.pending_drag = (endpoint, (lat, lon))


def _parameter(label: str, default: float, minimum: float, maximum: float | None = None, *, key: str):
    stored = st.session_state.saved_preferences.get(key)
    if type(stored) in (int, float) and minimum <= stored < float("inf"):
        if maximum is None or stored <= maximum:
            default = stored
    raw = st.text_input(label, value=str(default), key=key)
    try:
        value = float(raw.strip().replace(",", "."))
        if minimum <= value < float("inf") and (maximum is None or value <= maximum):
            return value
    except ValueError:
        pass
    bounds = f"от {minimum} до {maximum}" if maximum is not None else f"от {minimum}"
    st.error(f"Введите число {bounds}.")
    return None


def _calculate_and_store_routes(
    start: tuple[float, float],
    end: tuple[float, float],
    vehicle_model: VehicleModel,
    fuel_price: float,
    avoid_tolls: bool,
    query_label: str,
) -> None:
    routes = get_route_alternatives(
        start,
        end,
        avoid_tolls=avoid_tolls,
        min_routes=2,
        max_routes=3,
        compare_tolls=not avoid_tolls,
    )
    road_data = load_road_data(routes)
    evaluated = []
    for route in routes:
        result = evaluate_route(route, vehicle_model, fuel_price, road_data=road_data)
        if avoid_tolls:
            _price_route(result)
            if result["toll_detected"] or result["toll_items"] or result["tariff_choices"]["incomplete"]:
                continue
            result["name"] = f"Маршрут {len(evaluated) + 1}"
        evaluated.append(result)

    if not evaluated:
        if avoid_tolls:
            raise NoFreeRoute("Не удалось найти объезд. Измените точки или отключите «Избегать платных дорог».")
        raise RuntimeError("Не найден проезжаемый маршрут между выбранными точками.")

    st.session_state.route_avoid_tolls = avoid_tolls
    st.session_state.road_data = road_data
    st.session_state.model = vehicle_model
    st.session_state.price = fuel_price
    evaluated.sort(key=lambda result: result["time_h"])
    st.session_state["route_results"] = evaluated
    st.session_state["route_coords"] = [result["coordinates"] for result in evaluated]
    st.session_state["route_query"] = query_label
    st.session_state["route_start_coords"] = start
    st.session_state["route_end_coords"] = end
    st.session_state.selected_route = 0
    st.session_state.map_revision = st.session_state.get("map_revision", 0) + 1


def _price_route(result):
    if "tariff_choices" not in result:
        result["tariff_choices"] = suggested_sections(result)
    apply_quote(result, period, result["tariff_choices"], day=today)


def _tariff_reference(result):
    with st.expander("Справка о платных дорогах"):
        st.write(result["toll_status"])
        for name, amount in result["toll_items"].items():
            st.write(f"{name} · {amount:.0f} ₽")
        if result["tariff_choices"].get("msd"):
            st.caption("МСД · местный проезд в полдень бесплатный. В будни с 7 до 11 и с 16 до 20 "
                       "действует ставка 25 ₽ за участок. Для транзита возможна плата 950 ₽. "
                       "[Условия проезда](https://msd.mos.ru/faq)")
        if result.get("unpriced_roads"):
            st.caption("Без тарифа — " + ", ".join(result["unpriced_roads"]))
        if result["toll_cost_rub"] is None and result["fee_label"] == "Нет данных о платности":
            st.caption("Карта не подтвердила платность на части пути. Это не означает, что проезд платный.")
        if result["partial_toll"]:
            st.caption("Сумма включает только распознанные тарифы.")
        if result.get("estimated_free"):
            st.caption("Платных участков не найдено. Есть короткие разрывы в данных карты.")
        st.caption(
            "Дневная оценка на " + today.strftime("%d.%m.%Y") + " для I категории без транспондера. М-4 и М-11 · "
            + ("пн–чт" if period == "weekday" else "пт–вс и праздники")
            + ". Ночные, пиковые и индивидуальные тарифы не учтены."
        )
        st.markdown(
            "[Тарифы Автодора](https://avtodor-tr.ru/road/tariffs/) · "
            "[М-11, км 15–58](https://m11-neva.ru/rate/) · "
            "[М-4](https://route-info.ru/trassy/m-4-don/)"
        )


def _time(hours):
    minutes = round(hours * 60)
    return f"{minutes // 60} ч {minutes % 60:02d} мин" if minutes >= 60 else f"{minutes} мин"


def _comparison(results):
    for result in results:
        _price_route(result)
    fastest = min(results, key=lambda item: item["time_h"])
    choice, basis = comparison_choice(results)
    cheapest = choice if basis == "total" else None
    time, cost = st.columns(2)
    time.metric("Быстрее", fastest["name"], _time(fastest["time_h"]),
                delta_color="off", delta_arrow="off")
    if choice is not None:
        cost.metric("Дешевле", choice["name"], f"{choice['total_cost_rub']:.0f} ₽",
                    delta_color="off", delta_arrow="off")
        cost.caption(f"Бензин {choice['fuel_cost_rub']:.2f} ₽ + проезд {choice['toll_cost_rub']:.0f} ₽")
        if basis == "priced":
            cost.caption("Среди маршрутов с полной стоимостью. Неизвестные тарифы могут изменить результат.")
    else:
        cost.metric("Дешевле", "Нет полной суммы")
        cost.caption("Для всех вариантов не хватает данных о плате за проезд.")

    rows = []
    for result in results:
        fee = result["toll_cost_rub"]
        prefix = "от " if result["partial_toll"] else ""
        if result.get("estimated_free"):
            prefix = "≈ "
        subtotal = result["fuel_cost_rub"] + fee if fee is not None else None
        rows.append({
            "Маршрут": result["name"],
            "Длина, км": round(result["distance_km"], 1),
            "В пути": _time(result["time_h"]),
            "Топливо, л": round(result["fuel_l"], 2),
            "Топливо, ₽": round(result["fuel_cost_rub"], 2),
            "Проезд": f"{prefix}{fee:.0f} ₽" if fee is not None else result["fee_label"],
            "Всего": f"{prefix}{subtotal:.0f} ₽" if subtotal is not None else "—",
            "Средний расход, л/100 км": round(result["avg_consumption_l_100km"], 2),
        })
    st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)
    if any(item["partial_toll"] for item in results):
        st.caption("«От» — в сумму вошли только известные сборы. Остальные могут увеличить стоимость.")
    if any(item["estimated_free"] for item in results):
        st.caption("≈ 0 ₽ — платных участков не обнаружено, у карты есть короткие пробелы в покрытии.")
    if cheapest and fastest is not cheapest and fastest["toll_cost_rub"] is not None:
        saved = (cheapest["time_h"] - fastest["time_h"]) * 60
        extra = fastest["fuel_cost_rub"] + fastest["toll_cost_rub"] - cheapest["total_cost_rub"]
        if saved >= 1 and extra >= 1:
            qualifier = "как минимум " if fastest["partial_toll"] else ""
            st.caption(
                f"{fastest['name']} экономит {saved:.0f} мин по сравнению с вариантом "
                f"«{cheapest['name']}», но стоит {qualifier}на {extra:.0f} ₽ больше."
            )


def _recalculate(vehicle_model, price):
    state = st.session_state
    results = []
    for previous in state.route_results:
        result = evaluate_route(previous, vehicle_model, price, road_data=state.road_data)
        results.append(result)
    selected = results[state.selected_route]
    results.sort(key=lambda item: item["time_h"])
    state.route_results = results
    state.selected_route = next(i for i, item in enumerate(results) if item is selected)
    state.route_coords = [item["coordinates"] for item in results]
    state.model = vehicle_model
    state.price = price
    state.map_revision += 1


def _speed_table(result):
    st.subheader("Скорость по участкам")
    estimated_km = sum(
        row["Длина, км"] for row in result["sections"] if "оценка" in row["Источник"].lower()
    )
    if estimated_km:
        st.caption(
            f"На {estimated_km:.2f} из {result['distance_km']:.1f} км нет данных об ограничении. "
            "Для них указана оценка по трассе или типу дороги."
        )
    st.dataframe(
        pd.DataFrame(result["sections"]), hide_index=True, width="stretch",
        column_config={
            "Скорость, км/ч": st.column_config.NumberColumn(format="%.1f"),
            "От старта, км": st.column_config.NumberColumn(format="%.2f"),
            "Длина, км": st.column_config.NumberColumn(format="%.3f"),
            "Расход, л/100 км": st.column_config.NumberColumn(format="%.2f"),
            "Время, мин": st.column_config.NumberColumn(format="%.2f"),
            "Топливо, л": st.column_config.NumberColumn(format="%.3f"),
        },
    )


if "saved_preferences" not in st.session_state:
    st.session_state.saved_preferences = load_preferences()

with st.sidebar:
    st.header("Параметры поездки")
    fuel_price = _parameter("Цена топлива, ₽/л", 65, 0, key="fuel_price")

    st.divider()
    st.subheader("Автомобиль")
    vehicle_mass = _parameter("Масса автомобиля, кг", 1500, 500, 5000, key="vehicle_mass")
    cargo_mass = _parameter("Масса груза и пассажиров, кг", 200, 0, 2000, key="cargo_mass")

    with st.expander("Дополнительные параметры модели"):
        drag_area = _parameter("Cd · A, м²", 0.65, 0.2, 1.5, key="drag_area")
        rolling_resistance = _parameter("Сопротивление качению", 0.012, 0.005, 0.03, key="rolling_resistance")

    st.divider()
    avoid_tolls = st.checkbox(
        "Избегать платных дорог",
        value=False,
        help="Ищет объезд и исключает варианты, где обнаружены платные участки.",
    )

current_preferences = dict(
    fuel_price=fuel_price, vehicle_mass=vehicle_mass, cargo_mass=cargo_mass,
    drag_area=drag_area, rolling_resistance=rolling_resistance,
)
if "preference_baseline" not in st.session_state:
    st.session_state.preference_baseline = current_preferences.copy()
changes = {
    key: value for key, value in current_preferences.items()
    if value is not None and value != st.session_state.preference_baseline.get(key)
}
if changes:
    try:
        save_preferences(changes)
    except OSError:
        st.sidebar.warning("Не удалось записать настройки на диск.")
    else:
        st.session_state.preference_baseline.update(changes)

today = datetime.now(timezone(timedelta(hours=3))).date()
period = tariff_period(today)

if None in (fuel_price, vehicle_mass, cargo_mass, drag_area, rolling_resistance):
    st.warning("Проверьте параметры поездки в боковой панели.")
    st.stop()

vehicle = VehicleModel(
    vehicle_mass_kg=float(vehicle_mass),
    cargo_mass_kg=float(cargo_mass),
    drag_area_m2=float(drag_area),
    rolling_resistance=float(rolling_resistance),
)

st.subheader("Маршрут")
st.caption("Выберите подсказку или введите своё название и нажмите Enter. Для одноимённых мест укажите регион через запятую.")
cities = list(CITIES)
origin_col, destination_col = st.columns(2)
with origin_col:
    origin = st.selectbox("Откуда", cities, key="origin_city", index=cities.index("Москва"), accept_new_options=True)
with destination_col:
    destination = st.selectbox("Куда", cities, key="destination_city", index=cities.index("Санкт-Петербург"), accept_new_options=True)

search_clicked = st.button(
    "Найти и сравнить маршруты", type="primary", width="stretch"
)
drag = st.session_state.pop("pending_drag", None)
if search_clicked:
    if not (origin or "").strip() or not (destination or "").strip():
        st.error("Укажите начало и конец маршрута.")
        st.stop()
    else:
        try:
            with st.spinner("Сравниваем маршруты и уточняем ограничения скорости…"):
                start = geocode_city(origin)
                end = geocode_city(destination)
                _calculate_and_store_routes(
                    start,
                    end,
                    vehicle,
                    float(fuel_price),
                    bool(avoid_tolls),
                    f"{origin} → {destination}",
                )
        except NoFreeRoute as exc:
            st.info(str(exc))
            st.stop()
        except Exception as exc:
            st.error(f"Не удалось построить маршруты: {exc}")
            st.stop()

elif drag or ("route_results" in st.session_state and
              avoid_tolls != st.session_state.get("route_avoid_tolls", False)):
    endpoint, position = drag or (None, None)
    start = position if endpoint == "Начало" else st.session_state.route_start_coords
    end = position if endpoint == "Конец" else st.session_state.route_end_coords
    try:
        with st.spinner("Пересчитываем маршруты…"):
            _calculate_and_store_routes(
                start, end, vehicle, fuel_price, avoid_tolls,
                "По точкам на карте" if drag else st.session_state.route_query,
            )
    except NoFreeRoute as exc:
        st.session_state.map_revision += 1
        st.info(str(exc))
    except Exception as exc:
        # Remount Leaflet with the last successfully routed marker positions.
        st.session_state.map_revision += 1
        st.error(str(exc))

if "route_results" in st.session_state and avoid_tolls == st.session_state.get("route_avoid_tolls", False):
    if vehicle != st.session_state.model or fuel_price != st.session_state.price:
        _recalculate(vehicle, fuel_price)
    results = st.session_state["route_results"]
    route_coords = st.session_state["route_coords"]
    start_coords = st.session_state.get("route_start_coords")
    end_coords = st.session_state.get("route_end_coords")

    st.subheader(f"Результаты: {st.session_state.get('route_query', '')}")
    _comparison(results)
    if avoid_tolls and any(item["toll_cost_rub"] is None for item in results):
        st.warning("На найденных маршрутах платные дороги не обнаружены. Для части пути данные неполные.")

    st.subheader("Карта маршрутов")
    st.caption(
        "Перетащите зелёный или красный маркер для пересчёта. "
        "Нажмите на линию маршрута или его название на карте, чтобы увидеть подробности."
    )
    route_map = build_map(
        route_coords, results, start_coords, end_coords,
        dark=st.context.theme.type == "dark",
        revision=st.session_state.map_revision,
        selected=st.session_state.selected_route,
    )
    st_folium(
        route_map,
        key="route_editor_map",
        use_container_width=True,
        height=570,
        returned_objects=["last_clicked"],
        on_change=_handle_route_map_change,
    )

    selected = results[st.session_state.selected_route]
    st.subheader(selected["name"])
    metric_columns = st.columns(5)
    metric_columns[0].metric("Топливо", f"{selected['fuel_l']:.2f} л")
    metric_columns[1].metric(
        "Средний расход", f"{selected['avg_consumption_l_100km']:.2f} л/100 км"
    )
    metric_columns[2].metric("Дистанция", f"{selected['distance_km']:.1f} км")
    minutes = round(selected["time_h"] * 60)
    metric_columns[3].metric("В пути", f"{minutes // 60} ч {minutes % 60} мин")
    metric_columns[4].metric("Стоимость топлива", f"{selected['fuel_cost_rub']:.0f} ₽")

    _tariff_reference(selected)
    if selected["sections"]:
        _speed_table(selected)

    chart_left, chart_right = st.columns(2)
    with chart_left:
        st.plotly_chart(speed_chart(selected["profile"]), width="stretch")
    with chart_right:
        st.plotly_chart(fuel_chart(selected["profile"]), width="stretch")
