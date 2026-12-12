import csv
from functools import lru_cache
import os
import re
from pathlib import Path

import requests


# HFLabs / DaData, CC BY-SA 4.0. Источник и изменения указаны в README.
with Path(__file__).with_name("cities.csv").open(encoding="utf-8") as source:
    CITIES = {
        row["city"]: (float(row["latitude"]), float(row["longitude"]))
        for row in csv.DictReader(source)
    }


def _key(text):
    return " ".join(text.casefold().replace("ё", "е").split())


_LOCAL = {_key(name): coords for name, coords in CITIES.items()}
PHOTON_URL = os.getenv("PHOTON_URL", "https://photon.komoot.io/api/")


@lru_cache(maxsize=256)
def _lookup(query):
    response = requests.get(
        PHOTON_URL,
        params={"q": query, "limit": 10, "layer": ["city", "locality", "district"]},
        headers={"User-Agent": "EcoNavigator/1.0 (route planner)"}, timeout=(3, 10),
    )
    response.raise_for_status()
    name = _key(query.split(",")[0])
    candidates = []
    for feature in response.json()["features"]:
        props = feature["properties"]
        if _key(props.get("name") or "") != name:
            continue
        lon, lat = map(float, feature["geometry"]["coordinates"][:2])
        if -90 <= lat <= 90 and -180 <= lon <= 180:
            priority = (props.get("countrycode") != "RU", props.get("type") != "city")
            candidates.append((priority, (lat, lon)))
    if candidates:
        return min(candidates, key=lambda candidate: candidate[0])[1]
    return None


def geocode_city(city: str) -> tuple[float, float]:
    """Сначала локальный справочник, затем поиск введённого пункта по запросу."""
    query = " ".join(city.split())
    query = re.sub(r"^(?:город|г\.?|село|с\.|деревня|д\.|пос[её]лок|пгт\.?|пос\.)\s+", "", query, flags=re.I)
    if not query or not query.split(",")[0].strip():
        raise ValueError("Введите название населённого пункта.")
    local = _LOCAL.get(_key(query))
    if local:
        return local
    try:
        result = _lookup(query)
    except (requests.RequestException, KeyError, TypeError, ValueError, AttributeError) as exc:
        raise RuntimeError("Поиск населённых пунктов временно недоступен. Попробуйте ещё раз или выберите подсказку.") from exc
    if result is None:
        raise ValueError(f"Не удалось найти «{query}». Проверьте название и укажите регион через запятую.")
    return result
