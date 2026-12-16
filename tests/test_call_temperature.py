"""Call weather uses a fresh city reading, never a phone fix or a daily range."""
import asyncio
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from fairy import weather
from fairy.speech_text import spoken_answer


class Clock(datetime):
    instant = datetime(2026, 12, 16, 12, 9, tzinfo=UTC)

    @classmethod
    def now(cls, tz=None):
        return cls.instant.astimezone(tz)


@pytest.fixture
def city(monkeypatch):
    monkeypatch.setattr(weather, "datetime", Clock)
    monkeypatch.setattr(Clock, "instant", Clock.instant)
    data = {
        "timezone": "Asia/Shanghai", "utc_offset_seconds": 28800,
        "current_units": {"temperature_2m": "°C"},
        "current": {"time": "2026-12-16T20:00", "temperature_2m": -8.5, "weather_code": 2},
    }
    calls = []

    def upstream(request):
        args = dict(request.url.params)
        calls.append(args)
        if request.url.host == "geocoding-api.open-meteo.com":
            assert args == {"name": "鄂尔多斯", "language": "zh", "count": "5"}
            return httpx.Response(200, json={"results": [
                {"name": "异地", "feature_code": "PPL", "latitude": 3, "longitude": 12},
                {"name": "鄂尔多斯市", "feature_code": "PPLA", "latitude": 39.6, "longitude": 109.8},
            ]})
        assert request.url.host == "api.open-meteo.com"
        assert args["latitude"] == "39.6" and args["longitude"] == "109.8" and args["timezone"] == "auto"
        if "daily" in args:
            assert args["forecast_days"] == "7" and "current" not in args
            return httpx.Response(200, json={"timezone": "Asia/Shanghai", "daily": {
                "time": ["2026-12-16"], "weather_code": [1],
                "temperature_2m_min": [-15], "temperature_2m_max": [3],
            }})
        assert args["current"] == "temperature_2m,weather_code"
        return httpx.Response(200, json=data)

    return weather.CityForecasts(httpx.MockTransport(upstream)), calls, data


def test_current_reuses_public_city_and_preserves_daily_cache(city):
    service, calls, _ = city
    daily = asyncio.run(service.reply("鄂尔多斯", "今天"))
    assert "最低 -15°C" in daily and "最高 3°C" in daily
    result = asyncio.run(service.current_temperature("鄂尔多斯"))
    assert "鄂尔多斯" in result and "20:00" in result and "零下8.5摄氏度" in spoken_answer(result)
    assert "最高" not in result and "http" not in result
    assert asyncio.run(service.current_temperature("鄂尔多斯")) == result
    assert asyncio.run(service.reply("鄂尔多斯", "今天")) == daily
    assert len(calls) == 3


def test_current_rechecks_reading_age_even_within_cache_lifetime(city):
    service, calls, data = city
    data["current"]["time"] = "2026-12-16T19:40"
    assert asyncio.run(service.current_temperature("鄂尔多斯"))
    Clock.instant += timedelta(minutes=2)
    assert asyncio.run(service.current_temperature("鄂尔多斯")) is None
    assert sum("current" in request for request in calls) == 2


@pytest.mark.parametrize("key,value", [
    ("timezone", "Invalid/Zone"), ("timezone", "Asia/Tokyo"), ("utc_offset_seconds", -28800),
    ("current_units", {}), ("current_units", {"temperature_2m": "°F"}),
    ("current", {}), ("current", None), ("time", "2026-12-16T20:10"),
    ("time", "2026-12-16T19:38"), ("time", "2026-12-16"), ("time", "not-a-time"),
    ("temperature_2m", True), ("temperature_2m", "18"), ("temperature_2m", None),
    ("temperature_2m", -110), ("temperature_2m", 90),
])
def test_reject_invalid_reading_and_retry_without_stale_data(city, key, value):
    service, _, data = city
    target = data if key in data else data["current"]
    original = target[key]
    target[key] = value
    assert asyncio.run(service.current_temperature("鄂尔多斯")) is None
    target[key] = original
    assert asyncio.run(service.current_temperature("鄂尔多斯"))


def test_unavailable_service_does_not_guess_or_search():
    calls = []

    def down(request):
        calls.append(request.url.host)
        return httpx.Response(503)

    service = weather.CityForecasts(httpx.MockTransport(down))
    assert asyncio.run(service.current_temperature("鄂尔多斯")) is None
    assert calls == ["geocoding-api.open-meteo.com"]
