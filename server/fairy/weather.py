"""Dated city forecasts with a bounded per-service cache."""
import asyncio
import math
import time
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

from . import apple_services, weatherkit


CONDITIONS = {
    0: "晴", 1: "大部晴朗", 2: "多云", 3: "阴", 45: "有雾", 48: "有雾凇",
    51: "小毛毛雨", 53: "毛毛雨", 55: "较强毛毛雨", 56: "冻毛毛雨", 57: "冻毛毛雨",
    61: "小雨", 63: "中雨", 65: "大雨", 66: "冻雨", 67: "冻雨",
    71: "小雪", 73: "中雪", 75: "大雪", 77: "雪粒",
    80: "小阵雨", 81: "阵雨", 82: "强阵雨", 85: "阵雪", 86: "强阵雪",
    95: "雷暴", 96: "雷暴伴冰雹", 99: "强雷暴伴冰雹",
}


class CityForecasts:
    def __init__(self, transport=None, *, apple=True):
        self.apple = apple
        self.transport = transport
        self.cache = {}
        self._temperatures = {}

    @staticmethod
    def _recent(cache, city):
        row = cache.get(city)
        if row and time.monotonic() - row[0] < 600:
            expires = row[1].get("expires")
            if not expires or datetime.fromisoformat(expires) > datetime.now(UTC):
                return row[1:]

    @staticmethod
    def _remember(cache, city, forecast):
        cache.pop(city, None)
        if len(cache) >= 128:
            cache.pop(next(iter(cache)))
        cache[city] = (time.monotonic(), *forecast)

    async def reply(self, city, day, count=1):
        try:
            cached = self._recent(self.cache, city)
            if cached:
                answer = self.format(city, day, *cached, count=count)
                if answer:
                    return answer
            async with asyncio.timeout(6):
                forecast = await asyncio.to_thread(self.fetch, city)
            if forecast is None:
                return None
            data, lat, lon = forecast
            answer = self.format(city, day, data, lat, lon, count=count)
            if answer:
                self._remember(self.cache, city, forecast)
            return answer
        except (TimeoutError, httpx.HTTPError, ValueError, TypeError, KeyError, IndexError, AttributeError):
            return None

    def fetch(self, city):
        return self._request(city, current=False)

    async def current_temperature(self, city: str) -> str | None:
        """Read only a validated public city. Daily extremes cannot answer this question."""
        from .brief_intent import city_name

        from .language_terms import public_city
        # A public municipality can end with a character that also describes an address.
        city = city_name(city) or (city if isinstance(city, str) and public_city(city) else None)
        if not city:
            return None
        try:
            cached = self._recent(self._temperatures, city)
            if cached and (answer := self._format_current(city, cached[0])):
                return answer
            async with asyncio.timeout(6):
                result = await asyncio.to_thread(self._request, city, current=True)
            if result and (answer := self._format_current(city, result[0])):
                self._remember(self._temperatures, city, result)
                return answer
        except (TimeoutError, httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
            return None
        return None

    @staticmethod
    def _format_current(city, data):
        current = data["current"]
        value = current["temperature_2m"]
        if (data["current_units"]["temperature_2m"] != "°C" or type(value) not in (int, float)
                or not -90 <= value <= 60):
            return None
        # Open-Meteo reports local wall time. Compare absolute instants across DST
        # transitions and check the declared offset against the city's time zone.
        zone = ZoneInfo(data["timezone"])
        wall = datetime.fromisoformat(current["time"])
        if wall.tzinfo or "T" not in current["time"]:
            return None
        stamp = wall.replace(tzinfo=zone).astimezone(UTC)
        if "utc_offset_seconds" in data:
            offset = data["utc_offset_seconds"]
            if type(offset) is not int or abs(offset) > 14 * 3600:
                return None
            stamp = wall.replace(tzinfo=UTC) - timedelta(seconds=offset)
        if stamp.astimezone(zone).replace(tzinfo=None) != wall:
            return None
        if not timedelta() <= datetime.now(UTC) - stamp <= timedelta(minutes=30):
            return None
        return f"{city}当地{wall.month}月{wall.day}日 {wall:%H:%M}，气温{value:g}°C。" + (weatherkit.MARK if data.get("source") == weatherkit.SOURCE else "")

    def _request(self, city, *, current):
        # Reuse public city coordinates across lookups, never weather values.
        other = self._recent(self.cache if current else self._temperatures, city)
        with httpx.Client(transport=self.transport, trust_env=False, timeout=4) as client:
            use_apple = self.apple and apple_services.settings("weather")
            local = weatherkit.centre(city) if use_apple and not other else None
            if other:
                prior, lat, lon = other
                timezone = prior.get("timezone")
            elif local:
                lat, lon, timezone = local
            else:
                found = client.get("https://geocoding-api.open-meteo.com/v1/search",
                                   params={"name": city, "language": "zh", "count": 5})
                found.raise_for_status()
                place = next((p for p in found.json().get("results", []) if
                              p.get("name", "").removesuffix("市").casefold() == city.casefold()
                              and p.get("feature_code", "").startswith(("PPL", "ADM"))), None)
                if not place:
                    return None
                timezone = place.get("timezone")
                lat, lon = float(place["latitude"]), float(place["longitude"])
            if not -90 <= lat <= 90 or not -180 <= lon <= 180:
                return None
            if use_apple and timezone:
                apple = weatherkit.fetch(client, lat, lon, timezone, current)
                if apple:
                    return apple, lat, lon
            fields = ({"current": "temperature_2m,weather_code"} if current else
                      {"forecast_days": 7, "daily": "weather_code,temperature_2m_min,temperature_2m_max"})
            response = client.get("https://api.open-meteo.com/v1/forecast", params={
                "latitude": lat, "longitude": lon, "timezone": "auto", **fields,
            })
            response.raise_for_status()
            return response.json(), lat, lon

    @staticmethod
    def format(city, day, data, lat, lon, count=1, *, current=None):
        zone = ZoneInfo(data["timezone"])
        local_date = (current.astimezone(zone) if current else datetime.now(zone)).date()
        start = local_date + timedelta(days={"明天": 1, "后天": 2}.get(day, 0))
        daily = data["daily"]
        lines = []
        for offset in range(count):
            date = start + timedelta(days=offset)
            if date.isoformat() not in daily["time"]:
                return None
            i = daily["time"].index(date.isoformat())
            low, high = daily["temperature_2m_min"][i], daily["temperature_2m_max"][i]
            codes = weatherkit.CONDITIONS if data.get("source") == weatherkit.SOURCE else CONDITIONS
            condition = codes.get(daily["weather_code"][i])
            if not condition or not (math.isfinite(low) and math.isfinite(high) and low <= high):
                return None
            label = f"{date.month}月{date.day}日"
            if count == 1:
                lines.append(f"{city}{day}（{label}）预计{condition}，最低 {low:g}°C，最高 {high:g}°C。")
            else:
                lines.append(f"{label}：{condition}，{low:g}°C 至 {high:g}°C")
        if count > 1:
            lines.insert(0, f"{city}未来{count}天预报（从今天起）：")
        if data.get("source") == weatherkit.SOURCE:
            return "\n".join(lines) + "\n\n" + weatherkit.MARK
        source = (f"[预报来源：Open-Meteo](https://api.open-meteo.com/v1/forecast?latitude={lat:g}"
                  f"&longitude={lon:g}&timezone=auto&forecast_days=7&daily=weather_code,temperature_2m_min,temperature_2m_max)")
        return "\n".join(lines) + "\n\n" + source
