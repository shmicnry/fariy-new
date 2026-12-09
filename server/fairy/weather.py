"""Dated city forecasts with a bounded per-service cache."""
import asyncio
import math
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx


CONDITIONS = {
    0: "晴", 1: "大部晴朗", 2: "多云", 3: "阴", 45: "有雾", 48: "有雾凇",
    51: "小毛毛雨", 53: "毛毛雨", 55: "较强毛毛雨", 56: "冻毛毛雨", 57: "冻毛毛雨",
    61: "小雨", 63: "中雨", 65: "大雨", 66: "冻雨", 67: "冻雨",
    71: "小雪", 73: "中雪", 75: "大雪", 77: "雪粒",
    80: "小阵雨", 81: "阵雨", 82: "强阵雨", 85: "阵雪", 86: "强阵雪",
    95: "雷暴", 96: "雷暴伴冰雹", 99: "强雷暴伴冰雹",
}


class CityForecasts:
    def __init__(self, transport=None):
        self.transport = transport
        self.cache = {}

    async def reply(self, city, day):
        try:
            cached = self.cache.get(city)
            if cached and time.monotonic() - cached[0] < 600:
                answer = self.format(city, day, *cached[1:])
                if answer:
                    return answer
            async with asyncio.timeout(6):
                forecast = await asyncio.to_thread(self.fetch, city)
            if forecast is None:
                return None
            data, lat, lon = forecast
            answer = self.format(city, day, data, lat, lon)
            if answer:
                self.cache.pop(city, None)
                if len(self.cache) >= 128:
                    self.cache.pop(next(iter(self.cache)))
                self.cache[city] = (time.monotonic(), data, lat, lon)
            return answer
        except (TimeoutError, httpx.HTTPError, ValueError, TypeError, KeyError, IndexError, AttributeError):
            return None

    def fetch(self, city):
        with httpx.Client(transport=self.transport, trust_env=False, timeout=4) as client:
            found = client.get("https://geocoding-api.open-meteo.com/v1/search",
                                     params={"name": city, "language": "zh", "count": 5})
            found.raise_for_status()
            place = next((p for p in found.json().get("results", []) if
                          p.get("name", "").removesuffix("市").casefold() == city.casefold()
                          and p.get("feature_code", "").startswith(("PPL", "ADM"))), None)
            if not place:
                return None
            lat, lon = float(place["latitude"]), float(place["longitude"])
            response = client.get("https://api.open-meteo.com/v1/forecast", params={
                "latitude": lat, "longitude": lon, "timezone": "auto", "forecast_days": 3,
                "daily": "weather_code,temperature_2m_min,temperature_2m_max",
            })
            response.raise_for_status()
            return response.json(), lat, lon

    @staticmethod
    def format(city, day, data, lat, lon):
        local_date = datetime.now(ZoneInfo(data["timezone"])).date()
        target = local_date + timedelta(days={"明天": 1, "后天": 2}.get(day, 0))
        daily = data["daily"]
        if target.isoformat() not in daily["time"]:
            return None
        i = daily["time"].index(target.isoformat())
        low, high = daily["temperature_2m_min"][i], daily["temperature_2m_max"][i]
        if not (math.isfinite(low) and math.isfinite(high) and low <= high):
            return None
        condition = CONDITIONS.get(daily["weather_code"][i])
        if not condition:
            return None
        return (f"{city}{day}（{target.month}月{target.day}日）预计{condition}，"
                f"最低 {low:g}°C，最高 {high:g}°C。\n\n"
                f"[预报来源：Open-Meteo](https://api.open-meteo.com/v1/forecast?latitude={lat:g}"
                f"&longitude={lon:g}&timezone=auto&daily=weather_code,temperature_2m_min,temperature_2m_max)")
