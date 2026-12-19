"""Owner-initiated, one-turn iPhone location. Only the city reaches weather providers."""
from datetime import datetime, timezone
import re
from typing import Literal

from . import weatherkit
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


_PHONE_POSITION = re.compile(
    r"(?:(?:你)?(?:知不知道|知道|能不能告诉我|能告诉我|可以告诉我)|"
    r"(?:请问|麻烦|请)?(?:帮我|给我)?(?:查一下|查查|看看|告诉我|获取|查询)?)?"
    r"[，,、：:]?我(?:[，,、：:]?我)?(?:现在|当前|此刻|目前)?(?:具体|到底)?"
    r"(?:(?:处在|在)(?:哪(?:里|儿|个城市|个地方|个区)?|什么(?:地方|位置|城市))|"
    r"(?:所处|所在)的(?:地点|位置|城市)(?:是哪里|在哪里|在哪)?)"
    r"(?:吗|呢|吧|啊)?"
)


_POSITION_REQUEST = re.compile(
    r"(?:请|麻烦|帮我|你)?(?:(?:用|通过|使用)?(?:我(?:的)?)?(?:手机|设备|GPS|iPhone)?定位)?"
    r"获取我的?(?:当前|现在|具体|精确|实时)?的?(?:手机的?)?(?:定位|位置|经纬度)"
    r"|(?:请|麻烦)?(?:帮我|给我)?(?:查一下|查询|查查|看看|告诉我|查|获取|显示|发一下|看下)?"
    r"(?:(?:我现在的|我当前的|我的|我所在的)?(?:当前|现在|具体|精确|实时)?(?:位置|定位|经纬度)"
    r"|我需要具体的定位|定位一下|我(?:现在|当前|此刻)?(?:具体|到底)?在哪条街)(?:吗|呢|吧)?"
)


def asks_current_position(text):
    clean = re.sub(r"\s+", "", text).strip("。！？?!，,.")
    return clean not in ("定位", "位置", "经纬度") and any(
        pattern.fullmatch(clean) for pattern in (CURRENT_POSITION, _PHONE_POSITION, _POSITION_REQUEST)
    )


_STATUS = re.compile(
    r"(?:(?:请问|所以|那|为什么|怎么|刚才|到底|难道|可是|现在|你){0,5}"
    r"(?:能不能|不能|可不可以|可以|能否|是否|能|会不会|会|无法|支持|有没有|有|没有|不是|刚刚不是|怎么不能)"
    r"[^，。!?！？]{0,22}(?:定位|(?:获取|读取|查看|查到|知道)我(?:的)?(?:当前|现在|具体|精确|手机)?的?位置|获取手机位置|精确位置|经纬度)"
    r"(?:过|权限|功能|了|的权限|的能力|服务|到我|找到我|我|吗|嘛|么|吧|呢|呀|啊|获取我的位置|获取我手机位置){0,5}"
    r"|(?:我|你|手机|现在|当前|查看|检查|一下|的|是否|有没有|有|请|帮我){0,8}定位权限(?:开了|开启了|允许了|有|是否开启|怎么样|吗|呢|了吗)?"
    r"|(?:你)?(?:刚刚|刚才)(?:不是|不是已经|已经|明明)?(?:定位|获取位置)(?:过|了|成功|吗|呢){0,4})"
)
_LOCAL_WEATHER = re.compile(
    # “你能查天气吗” is a capability check. “你能帮我查…” requests a lookup.
    r"(?:(?:请问|请你?|麻烦你?)?(?:帮我|给我)?|你?(?:能不能|可不可以|能否|能|可以)?(?:帮我|给我)|我想知道)"
    r"(?:查询?(?:一下|下)?|查查|看看|看一下|告诉我|获取|显示|发一下|看下)?"
    r"(?:(?:我的?)?(?:现在|当前|目前|此刻)?(?:所在|所处)的?(?:这个)?(?:位置|地点|地方|城市|地)"
    r"|(?:我的?(?:现在|当前|目前|此刻)?的?|当前|现在)(?:这个)?(?:位置|城市)"
    r"|我?这(?:里|儿|边)|我这|当地|本地|附近|今天|明天|后天|现在|当前|目前|此刻"
    r"|未来[一二两三四五六七0-9]+天|一周|的){0,5}"
    r"(?:(?:天气(?:预报)?|气温|温度)(?:怎么样|怎样|咋样|如何|好吗|(?:是|有)?(?:多少(?:(?:摄氏)?度)?|几(?:摄氏)?度))?"
    r"|(?:是|有)?(?:多少|几)(?:摄氏)?度)(?:呢|吗|呀|啊)?"
)


def asks_location_status(text):
    phrase = re.sub(r"\s+", "", text).strip("。！？?!，,.")
    if re.search(r"别人|他人|她的|他的|发给|上传|第三方|翻译|假设|如果|不要|别再|帮我|给我|提醒|简报|订阅", phrase):
        return False
    return bool(_STATUS.fullmatch(phrase))


def asks_city_only(text):
    phrase = re.sub(r"\s+", "", text).strip("。！？?!，,.")
    if re.fullmatch(r"(?:请|麻烦)?(?:帮我|给我)?(?:告诉我|查一下|查查|查询|看看|获取)?"
                    r"我(?:现在|目前|当前|此刻)?(?:所在|所处)的城市(?:是哪里|在哪里|在哪)?(?:吗|呢|吧|啊)?", phrase):
        return True
    if re.fullmatch(r"(?:(?:你)?(?:知不知道|知道|能告诉我|可以告诉我)|麻烦告诉我|请告诉我|告诉我|请问)?"
                    r"(?:现在|目前|当前|此刻)?我(?:现在|目前|当前|此刻|具体|到底)*在(?:哪个|哪座|什么)城市(?:吗|呢|吧)?", phrase):
        return True
    return bool(re.fullmatch(r"(?:请|帮我)?(?:(?:用|使用|获取)当前城市|仅获取本次城市|重新定位|你?定位获取我手机位置"
                             r"|(?:用|通过|使用)?手机定位获取(?:我所在的?|当前)城市)", phrase))


def asks_local_weather(text):
    from .grounding import dependent
    if pair := dependent(text):
        text=pair[0]
    # Allow spoken pauses without extracting a command from a longer sentence.
    phrase = re.sub(r"[\s，,、。:：]+", "", text).strip("！？?!.")
    return phrase not in ("天气", "天气预报", "气温", "温度", "几度", "多少度") and bool(_LOCAL_WEATHER.fullmatch(phrase))


LOCATION = "我支持在 iPhone 上按需定位。查询当地气温只需城市，定位权限以手机当前状态为准。"
WEATHER = "我可以查询城市天气。可以说「我这里天气怎么样」，或指定城市。每日简报只按确认保存的城市查询，不会自动跟踪手机。"
STATUS = {
    "denied": "iPhone 未允许定位。可以在「设置 → 隐私与安全性 → 定位服务 → Fairy」中开启使用期间访问，也可以直接告诉我城市。",
    "restricted": "当前系统限制了定位，无法通过再次申请解除。查天气也可以直接告诉我城市。",
    "authorized": "这台 iPhone 已允许使用定位。这次只核对了权限，没有获取位置。",
    "undetermined": "还未申请定位授权。需要查询时，说「我这里天气怎么样」或「获取我的精确位置」，手机会向你申请权限。",
    "unavailable": "这次暂时无法核实手机定位状态，可以在 iPhone 前台重试。",
    "stale": "上次的位置已过期，需要重新获取。",
}


def status_answer(status=None, previous=None):
    parts = ["我支持通过 iPhone 按需定位。"]
    if previous in ("precise", "approximate", "city") and status not in ("denied", "restricted", "undetermined"):
        parts.append("刚才已成功取得手机所在城市。" if previous == "city" else "刚才已成功定位一次。")
    elif previous in STATUS and previous != "authorized" and not status:
        parts.append("上次检查的结果仅供参考。" + STATUS[previous])
    if status in STATUS:
        parts.append(STATUS[status])
    else:
        parts.append("当前权限还需要由手机核实。")
    parts.append("查天气只需城市，不需要精确坐标。")
    return "".join(parts)


class DeviceLocation(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    purpose: Literal["position", "weather"]
    status: Literal["precise", "approximate", "city", "denied", "unavailable", "stale", "authorized", "undetermined", "restricted"]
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
        if self.status not in ("city", "precise", "approximate") and (self.city is not None or self.measured_at):
            raise ValueError("A status check cannot carry a location")
        if self.status in ("authorized", "undetermined") and self.purpose != "position":
            raise ValueError("Expected permission check")
        return self


def weather_period(question):
    day = next((d for d in ("明天", "后天") if d in question), "今天")
    span = re.search(r"(\d+|[一二两三四五六七八九十]+)天|一周", question)
    if not span:
        return day, 1
    digits = span[1]
    chinese = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7}
    count = 7 if not digits else (int(digits) if digits.isdecimal() and len(digits) < 3 else chinese.get(digits, 0))
    return day, count


async def location_answer(location, question, forecasts, *, prefer_current=False):
    route = {"provider": "iphone_location", "cloud_used": False, "location_result": location.status}
    if location.status in ("precise", "approximate") and not asks_city_only(question) and (
            not asks_current_position(question) or asks_location_status(question) or "城市" in question):
        # An older client may have attached coordinates to unrelated text.
        # Never display them or turn them into evidence of an accepted fix.
        return "这次没有使用手机位置。查天气只需提供城市名。", {"provider": "capabilities", "cloud_used": False}
    if location.status in ("authorized", "undetermined", "restricted"):
        reply = STATUS[location.status]
    elif location.status == "denied":
        reply = "Fairy 没有定位权限。请在 iPhone 的「设置 → 隐私与安全性 → 定位服务 → Fairy」中允许使用 App 期间访问。"
    elif location.status == "stale" or (location.measured_at and not -15 <= (
        datetime.now(timezone.utc) - location.measured_at).total_seconds() <= 180):
        route["location_result"] = "stale"
        reply = "这次的位置已过期，请重新发起定位。"
    elif location.status == "unavailable":
        reply = "这次没能从 iPhone 取得可用位置。请确认定位服务已开启，稍后再试。"
    elif asks_city_only(question):
        from .brief_intent import city_name
        if not city_name(location.city):
            return "手机未返回城市名称。请在 iPhone 上重新获取城市。", {**route, "location_result": "unavailable"}
        route["location_result"] = "city"
        return f"这次手机定位到的城市是{location.city}。没有保存订阅，也没有查询天气。", {**route, "city_only": True}
    elif location.purpose == "weather":
        if not asks_local_weather(question):
            return ("我未查询天气，也未设置订阅。要组合新闻和气温，请在文字聊天中说明每天几点发送，并确认需要保存的城市。",
                    {"provider": "capabilities", "cloud_used": False})
        day, count = weather_period(question)
        if not 1 <= count <= 7:
            return "目前可以查未来 1 至 7 天的逐日预报。", route
        from .brief_intent import city_name
        city = city_name(location.city)
        if not city:
            return "未能核实城市名称，没有向天气服务发送位置。请仅提供城市名。", {**route, "location_result": "unavailable"}
        if prefer_current and day == "今天" and count == 1:
            answer = await forecasts.current_temperature(city)
            if answer:
                return answer, {**route, "provider": weatherkit.provider(answer), "weather_city": city, "current": True}
            return f"手机返回的城市是{city}，但暂时没查到最新气温。", {**route, "forecast_missing": True}
        reply = await forecasts.reply(city, day, count)
        if reply:
            from .grounding import dependent, advice
            if parts := dependent(question):
                reply=advice(reply,parts[1])
                route["advice"]=parts[1]
            return reply, {**route, "provider": weatherkit.provider(reply), "weather_city": city, "weather_day": day, "forecast_days": count}
        return f"手机定位到{city}，但暂时没取到当地预报。", {**route, "forecast_missing": True}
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
        from .grounding import dependent
        from .understanding import weather_request
        partial = dependent(question)
        day, count, _ = weather_request(partial[0] if partial else question)
        route.update(weather_day=day, forecast_days=count)
        if partial:
            route["advice"] = partial[1]
    return reply, route
