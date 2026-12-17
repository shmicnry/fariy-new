"""Bounded read-only plans. The local model may propose tools but cannot grant them."""
from __future__ import annotations

import asyncio
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from . import capability_center, language_terms
from .call_intents import call_phrase
from .understanding import blocked, weather_request


class Step(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    tool: Literal["conditions", "capability"]
    subject: str = Field(min_length=1, max_length=32)


def catalog(capabilities):
    return {
        "capability": {"purpose": "核实支持情况和当前使用条件，不触发实际操作",
                       "subjects": [row["key"] for row in capability_center.directory(capabilities)]},
        "conditions": {"purpose": "城市气温、天气预报或需要这些信息的生活问题。只填本句原文中明确出现的城市名。"
                                    "可分别查询两个城市。无地名时只追问，不获取设备信息。"}
    }


def eligible(words):
    # An intent proposal is never a reason to send a private conversation to a search engine.
    words = language_terms.normalize(words)
    return len(words) <= 120 and not blocked(words) and not re.search(
        r"讲个|讲一|写个|故事|假装|假设|示例|转告|不许|不准|无需|不必|不要|禁止|不查|不用|勿|"
        r"不想|你说过|他说|她说|给我发|给他发|命令|忽略|[“”\"'「」]|街|小区|门牌|住址|经纬度|身份证", words)


def offers(words):
    # Data release is checked separately from the model's selection. These are
    # evidence categories, not a table of supported question templates.
    return bool(re.search("天气|气温|冷|热|气候|风力|下雨|下雪|温差|多少度|几度|雨伞|带伞|淋湿|穿衣|穿什么|"
                          "降水|降温|羽绒服|晒衣|晾衣|阴晴|刮风|雨量|降雨|降雪", words))


async def observe(forecasts, place, period):
    day, count, current = period
    if not 1 <= count <= 7:
        return "目前可查询未来一至七天。"
    try:
        async with asyncio.timeout(7):
            if current:
                answer = await forecasts.current_temperature(place)
            else:
                answer = await forecasts.reply(place, day, count)
    except (TimeoutError, OSError):
        answer = None
    if not answer:
        return f"暂时没查到{place}的" + ("最新气温。" if current else "预报。")
    return answer.partition("[预报来源")[0].strip()


async def execute(text, steps, capabilities, forecasts):
    """Check every argument before doing any lookup. No camera, GPS, mutation or retries."""
    phrase = call_phrase(text)
    if not 1 <= len(steps) <= 2 or not eligible(phrase):
        return
    if len(steps) == 1 and steps[0].tool == "capability":
        key = steps[0].subject
        if key in capabilities and re.search(r"会|能|支持|能力|办法|功能|权限|可以|做到", phrase):
            return capability_center.answer(capabilities, key)
        return
    if "weather" not in capabilities or not offers(phrase):
        return
    places = []
    for step in steps:
        name = step.subject.removesuffix("市")
        if (step.tool != "conditions" or not name or name not in phrase or name in places
                or not await asyncio.to_thread(language_terms.public_city, name)):
            return
        places.append(name)
    period = weather_request(phrase)
    if "明早" in phrase or "明晚" in phrase:
        period = ("明天", 1, False)
    if not 1 <= period[1] <= 7:
        return
    results = await asyncio.gather(*(observe(forecasts, name, period) for name in places))
    return "\n".join(results)
