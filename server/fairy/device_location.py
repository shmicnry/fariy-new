"""Owner-initiated, one-turn iPhone location. Only the city reaches weather providers."""
from datetime import datetime, timezone
import re
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator


CURRENT_POSITION = re.compile(
    r"(?:(?:你)?(?:知不知道|知道|能告诉我|可以告诉我)|麻烦告诉我|请告诉我)?"
    r"(?:现在|目前|当前|此刻)?我(?:现在|目前|当前|此刻|具体|到底)*"
    r"在(?:哪(?:个城市|个地方|个区|里|儿)?|什么(?:城市|地方|位置))(?:吗|呢|吧)?"
    r"|(?:请|帮我)?(?:获取|查询|查一下|告诉我)?我(?:的)?(?:当前|现在|具体|实时|精确)*"
    r"(?:定位|位置|经纬度|地址)(?:在?哪(?:里|儿)?)?(?:吗|呢|吧)?"
    r"|(?:你能|你可以|能不能|可不可以)(?:获取|查看|查到)我(?:的)?(?:当前|现在|具体|精确)*"
    r"(?:定位|位置|经纬度)(?:吗|呢)?"
)


def asks_current_position(text):
    clean = re.sub(r"\s+", "", text).strip("。！？?!，,.")
    return CURRENT_POSITION.fullmatch(clean) is not None


class DeviceLocation(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    purpose: Literal["position", "weather"]
    status: Literal["precise", "approximate", "city", "denied", "unavailable", "stale"]
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    accuracy_m: float | None = Field(default=None, ge=0, le=1000000)
    measured_at: AwareDatetime | None = None
    city: str | None = Field(default=None, min_length=1, max_length=100, pattern=r"^[\p{L}\p{M} .’'-]+$")
    address: str | None = Field(default=None, max_length=220)

    @model_validator(mode="after")
    def valid_fix(self):
        point = (self.latitude, self.longitude, self.accuracy_m)
        if self.status in ("precise", "approximate"):
            if self.purpose != "position" or None in point or not self.measured_at:
                raise ValueError("Incomplete position fix")
        elif any(x is not None for x in point) or self.address is not None:
            raise ValueError("Unexpected position details")
        if self.status == "city" and (self.purpose != "weather" or not self.city or not self.measured_at):
            raise ValueError("Expected city weather context")
        return self


async def location_answer(location, question, forecasts):
    route = {"provider": "iphone_location", "cloud_used": False}
    if location.status == "denied":
        reply = "Fairy 没有定位权限。请在 iPhone 的「设置 → 隐私与安全性 → 定位服务 → Fairy」中允许使用 App 期间访问。"
    elif location.status == "stale" or (location.measured_at and not -15 <= (
        datetime.now(timezone.utc) - location.measured_at).total_seconds() <= 180):
        reply = "这次的位置已过期，请重新发起定位。"
    elif location.status == "unavailable":
        reply = "这次没能从 iPhone 取得可用位置。请确认定位服务已开启，稍后再试。"
    elif location.purpose == "weather":
        day = next((d for d in ("明天", "后天") if d in question), "今天")
        span = re.search(r"(\d+|[一二两三四五六七八九十]+)天|一周", question)
        count = 1
        if span:
            digits = span[1]
            chinese = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7}
            count = 7 if not digits else (int(digits) if digits.isdecimal() and len(digits) < 3 else chinese.get(digits, 0))
            if not 1 <= count <= 7:
                return "目前可以查未来 1 至 7 天的逐日预报。", route
        city = location.city.removesuffix("市") or location.city
        reply = await forecasts.reply(city, day, count)
        if reply:
            return reply, {**route, "provider": "open-meteo", "weather_city": city, "weather_day": day, "forecast_days": count}
        return f"手机定位到{city}，但暂时没取到当地预报。", route
    else:
        approximate = location.status == "approximate"
        reply = "iPhone 提供的是大致位置。" if approximate else "这是你 iPhone 刚测到的位置。"
        if location.address and not approximate:
            reply += f"\n附近地址：{location.address}"
        elif location.city:
            reply += f"\n所在城市：{location.city}"
        reply += f"\n纬度 {location.latitude:.6f}，经度 {location.longitude:.6f}，估计水平误差约 {location.accuracy_m:.0f} 米。"
        if approximate:
            reply += "\n要获取更准确的位置，可以在 Fairy 的定位权限里打开「精确位置」。"
        return reply, route
    if location.purpose == "weather":
        reply += "也可以直接告诉我城市名。"
        route.update(weather_day="明天" if "明天" in question else "后天" if "后天" in question else "今天", forecast_days=1)
    return reply, route
