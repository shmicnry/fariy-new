"""Live-call requests that have authoritative local answers or control the call."""
from datetime import datetime, timezone
import os
import re
import unicodedata

from .chat_reminders import local_zone
from .device_location import asks_current_position


_SIMPLE = str.maketrans("現幾點鐘時間這裡麼嗎掛話處當體實獲經緯顯結束撥電話號對訴個兒",
                        "现几点钟时间这里么吗挂话处当体实获经纬显结束拨电话号对诉个儿")
_HANG_UP = re.compile(
    r"(?:(?:好|嗯|行|那|再见|拜拜)[，,、]*)?(?:(?:我|咱们|我们)(?:就|要|先)?|你(?:先)?|请|帮我|可以)?"
    r"(?:挂(?:断)?(?:电话|通话)?(?:了|啦|吧)|挂断(?:电话|通话)?|结束(?:这次|本次)?(?:电话|通话))(?:啊|哈)?"
    r"(?:[，,、。]*(?:拜拜|再见|晚安|回头聊))*"
)
_TIME = re.compile(
    r"(?:请问|告诉我|帮我看一下|看一下)?(?:(?P<host>你(?:那边|那里|这边|这里|那儿|这儿|当地)|后台|服务端)"
    r"|我(?:这里|这边|这儿|当地))?"
    r"(?:现在|当前|目前|此刻|今天)?(?:是)?(?:的)?"
    r"(?:几点(?:钟)?|什么时间|(?:时间)?(?:是几点|是几点钟)|时间(?:是多少|是什么|是啥|多少)?|几月几号|几号|星期几)(?:了|啊|呢|吗)?"
)
_HOST_POSITION = re.compile(
    r"(?:请问|告诉我|我想知道)?(?:你|fairy|你后端|你的后端|你的后台|后台|服务器|后台mac)"
    r"(?:现在|目前|当前|具体|到底|所处的|所在的|运行的)*"
    r"(?:在(?:哪里|哪儿|哪|哪个城市|哪个地方|什么地方|什么位置)|的位置(?:在哪(?:里|儿)?)?|所处(?:的)?地点)"
    r"(?:吗|呢|啊)?", re.I,
)
_PHONE_POSITION = re.compile(
    r"(?:(?:你)?(?:知不知道|知道|能不能告诉我|能告诉我|可以告诉我)|"
    r"(?:请问|麻烦|请)?(?:帮我|给我)?(?:查一下|查查|看看|告诉我|获取|查询)?)?"
    r"[，,、：:]?我(?:[，,、：:]?我)?(?:现在|当前|此刻|目前)?(?:具体|到底)?"
    r"(?:(?:处在|在)(?:哪(?:里|儿|个城市|个地方|个区)?|什么(?:地方|位置|城市))|"
    r"(?:所处|所在)的(?:地点|位置|城市)(?:是哪里|在哪里|在哪)?)"
    r"(?:吗|呢|吧|啊)?"
)


def call_intent(text):
    phrase = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text).translate(_SIMPLE)).strip("。?!，,.")
    phrase = re.sub(r"^(?:嘿|嗨)?fairy[,，、:：]", "", phrase, flags=re.I)
    if _HANG_UP.fullmatch(phrase):
        return "hang_up"
    if match := _TIME.fullmatch(phrase):
        return "host_time" if match["host"] else "phone_time"
    if asks_current_position(phrase) or _PHONE_POSITION.fullmatch(phrase):
        return "phone_position"
    if _HOST_POSITION.fullmatch(phrase):
        return "host_position"
    return None


def call_fact(intent, phone_timezone):
    if intent == "host_position":
        city = os.getenv("FAIRY_HOST_CITY", "").strip()
        if city and len(city) <= 60 and all(char.isalpha() or char in " -·" for char in city):
            return f"我运行在{city}的后台 Mac 上。"
        return "我运行在你的后台 Mac 上。后台还没有登记这台 Mac 所在的城市。"
    zone = (local_zone(phone_timezone) if intent == "phone_time" else
            local_zone(os.getenv("FAIRY_DAY_TIMEZONE")) if os.getenv("FAIRY_DAY_TIMEZONE") else datetime.now().astimezone().tzinfo)
    if zone is None:
        return "这次通话没能确认时区，请先检查设备的时区设置。"
    local = datetime.now(timezone.utc).astimezone(zone)
    minutes = f"{local.minute}分" if local.minute else "整"
    day = "一二三四五六日"[local.weekday()]
    prefix = "你手机的时间是" if intent == "phone_time" else "后台 Mac 的时间是"
    return f"{prefix}{local.month}月{local.day}日，星期{day}，{local.hour}点{minutes}。"
