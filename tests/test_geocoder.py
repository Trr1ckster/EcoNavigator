from unittest.mock import Mock

import pytest
import requests

from routing import geocoder


def test_local_city_is_offline(monkeypatch):
    lookup = Mock()
    monkeypatch.setattr(geocoder, "_lookup", lookup)
    assert geocoder.geocode_city(" г.  москва ") == geocoder.CITIES["Москва"]
    lookup.assert_not_called()


def test_custom_city_with_region_and_cache(monkeypatch):
    geocoder._lookup.cache_clear()
    response = Mock()
    response.json.return_value = {"features": [
        {"properties": {"name": "Другое место"}, "geometry": {"coordinates": [38, 56]}},
        {"properties": {"name": "Дивеево", "countrycode": "RU", "type": "city"},
         "geometry": {"coordinates": [43.24, 55.04]}},
    ]}
    get = Mock(return_value=response)
    monkeypatch.setattr(geocoder.requests, "get", get)
    for _ in range(2):
        assert geocoder.geocode_city("село Дивеево, Нижегородская область") == (55.04, 43.24)
    get.assert_called_once()
    assert get.call_args.kwargs["params"]["q"] == "Дивеево, Нижегородская область"
    geocoder._lookup.cache_clear()


def test_unknown_place_and_service_error(monkeypatch):
    get = Mock()
    get.return_value.json.return_value = {"features": []}
    monkeypatch.setattr(geocoder.requests, "get", get)
    with pytest.raises(ValueError, match="регион"):
        geocoder.geocode_city("Неизвестный пункт 123")
    get.side_effect = requests.Timeout()
    with pytest.raises(RuntimeError, match="недоступен"):
        geocoder.geocode_city("Другой неизвестный пункт 123")
    geocoder._lookup.cache_clear()
