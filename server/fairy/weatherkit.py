"""Apple Weather for public city centres. Never accept handset coordinates."""
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

import httpx

from . import apple_services


SOURCE = "Apple Weather"
LEGAL = "https://developer.apple.com/weatherkit/data-source-attribution/"
MARK = "（来源：Apple Weather）"
CONDITIONS = {
    "Clear": "晴", "MostlyClear": "大部晴朗", "PartlyCloudy": "局部多云",
    "MostlyCloudy": "多云", "Cloudy": "阴", "Foggy": "有雾", "Haze": "霾",
    "Breezy": "微风", "Windy": "大风", "Smoky": "烟雾", "BlowingDust": "扬尘",
    "Drizzle": "毛毛雨", "Rain": "雨", "HeavyRain": "大雨", "SunShowers": "太阳雨",
    "Snow": "雪", "Flurries": "小雪", "HeavySnow": "大雪", "SunFlurries": "太阳雪",
    "Sleet": "雨夹雪", "BlowingSnow": "吹雪", "Blizzard": "暴风雪", "Hail": "冰雹",
    "FreezingDrizzle": "冻毛毛雨", "FreezingRain": "冻雨", "WintryMix": "雨雪混合",
    "Thunderstorms": "雷暴", "IsolatedThunderstorms": "局部雷暴",
    "ScatteredThunderstorms": "分散性雷暴", "StrongStorms": "强风暴",
    "Frigid": "严寒", "Hot": "炎热", "TropicalStorm": "热带风暴", "Hurricane": "飓风",
}


@lru_cache(maxsize=1)
def _cities():
    from geonamescache import GeonamesCache
    result = {}
    for place in GeonamesCache().get_cities().values():
        if place["countrycode"] not in {"CN", "HK", "TW", "MO"}:
            continue
        for name in place["alternatenames"]:
            if name.endswith("市"):
                value = (place["latitude"], place["longitude"], place["timezone"])
                previous = result.setdefault(name[:-1], value)
                if previous != value:
                    result[name[:-1]] = None
    return result


def centre(city):
    return _cities().get(city.removesuffix("市"))


def _time(value):
    date = datetime.fromisoformat(value)
    if not date.tzinfo:
        raise ValueError("missing_offset")
    return date


def _degrees(n):
    if type(n) not in (float, int) or not -90 <= n <= 60:
        raise ValueError("temperature")
    return n


def fetch(client, lat, lon, timezone, current):
    """Normalize only the selected data set, without trusting its timestamp or units."""
    try:
        zone = ZoneInfo(timezone)
        token = apple_services.token("weather")
        if not token:
            return
        kind = "currentWeather" if current else "forecastDaily"
        response = client.get(f"https://weatherkit.apple.com/api/v1/weather/zh-Hans/{lat:.4f}/{lon:.4f}",
                              headers={"Authorization": "Bearer " + token},
                              params={"timezone": timezone, "dataSets": kind}, timeout=2.5,
                              follow_redirects=False)
        response.raise_for_status()
        data = response.json()[kind]
        now = datetime.now(UTC)
        expires = data.get("metadata", {}).get("expireTime")
        if expires and _time(expires) <= now:
            return
        result = {"timezone": timezone, "source": SOURCE, "expires": expires}
        if current:
            at = _time(data["asOf"])
            if not timedelta() <= now - at <= timedelta(minutes=30):
                return
            local = at.astimezone(zone)
            result.update(current={"time": local.replace(tzinfo=None).isoformat(),
                                   "temperature_2m": _degrees(data["temperature"])},
                          utc_offset_seconds=int(local.utcoffset().total_seconds()),
                          current_units={"temperature_2m": "°C"})
        else:
            days = dict(time=[], weather_code=[], temperature_2m_min=[], temperature_2m_max=[])
            for item in data["days"][:10]:
                day = _time(item["forecastStart"]).astimezone(zone).date()
                low, high = _degrees(item["temperatureMin"]), _degrees(item["temperatureMax"])
                code = item["conditionCode"]
                if low > high or code not in CONDITIONS or day.isoformat() in days["time"]:
                    return
                days["time"].append(day.isoformat())
                days["weather_code"].append(code)
                days["temperature_2m_min"].append(low)
                days["temperature_2m_max"].append(high)
            if now.astimezone(zone).date().isoformat() not in days["time"]:
                return
            result["daily"] = days
        return result
    except (httpx.HTTPError, ValueError, KeyError, AttributeError, TypeError, OSError, OverflowError):
        return None


def provider(answer):
    return "weatherkit" if MARK in answer else "open-meteo"
