"""Short-lived public exchanges. No DB handle, session retrieval, app commands or device data."""
import asyncio
import re
import time
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from . import language_terms, read_tools, understanding
from .call_intents import call_phrase, call_intent
from .models import ModelError
from .service import fail


class Exchange(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    text: str = Field(min_length=1, max_length=240)
    reply: str = Field(min_length=1, max_length=240)


class VoiceTurn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    text: str = Field(min_length=1, max_length=240)
    turns: list[Exchange] = Field(default_factory=list, max_length=2)
    public_data: bool = Field(False, strict=True)


def subject(words, previous, pending):
    if not read_tools.eligible(words):
        return
    slot = understanding.city_slot(words, pending)
    if slot:
        name, period, explicit = slot
        if (pending or explicit or read_tools.offers(words)) and language_terms.public_city(name):
            return name, period
        return
    if previous and re.fullmatch(r"(?:那|那么)?(?:今天|明天|后天)(?:的)?(?:天气|气温|温度)?(?:呢|怎么样|如何)?", words):
        return previous[0], understanding.weather_request(words)


def conditions(body):
    place = pending = None
    for message in [*body.turns, body]:
        words = call_phrase(message.text)
        place = subject(words, place, pending)
        pending = None
        if not place and call_intent(words) == "local_weather" and read_tools.eligible(words):
            # The preceding request supplies the time range, never a remembered location.
            pending = (time.monotonic() + 1, understanding.weather_request(words))
    return place


async def answer(body, router, forecasts):
    phrase = call_phrase(body.text)
    intent = call_intent(phrase)
    if intent == "hang_up":
        return {"reply":"已结束。", "end":"true"}
    if intent in ("phone_position", "host_position", "location_status"):
        return {"reply":"免解锁对话不会访问设备位置。请解锁后在 Fairy 中继续。"}
    place = await asyncio.to_thread(conditions, body) if body.public_data else None
    if place and forecasts:
        # Only the gazetteer-validated city reaches an existing weather provider.
        result = await read_tools.observe(forecasts, *place)
        return {"reply":result[:240]}
    if place or intent == "local_weather" or understanding.city_slot(phrase, None):
        if not body.public_data:
            return {"reply":"公开城市天气查询尚未开启。解锁后可在声纹与唤醒中开启。"}
        if not forecasts:
            return {"reply":"天气服务暂不可用。"}
        return {"reply":"请说出要查询的城市。获取手机位置需要解锁。"}
    conf = router.settings.runtime()
    base = conf["ollama_base_url"]
    if not conf["ollama_model"] or urlsplit(base).hostname not in {"localhost","127.0.0.1","::1"}:
        fail(503, "local_voice_unavailable")
    messages = [{"role":"system","content":"你是 Fairy，处于免解锁公开问答模式。只回答一般知识，简短口语。没有个人资料、实时数据或工具。涉及个人信息、实时查询或实际操作，请用户解锁后继续，禁止声称已执行。"}]
    for item in body.turns:
        messages.extend([{"role":"user","content":item.text},{"role":"assistant","content":item.reply}])
    messages.append({"role":"user","content":body.text})
    try:
        result = await router._json(base + "/api/chat", 12, body={
            "model":conf["ollama_model"], "stream":False, "think":False, "options":{"num_predict":96},
            "messages":messages})
        reply = result["message"]["content"].strip()
        if reply and not result["message"].get("tool_calls"):
            return {"reply":reply[:240]}
    except (ModelError, KeyError, TypeError, AttributeError, TimeoutError, OSError):
        pass
    fail(503, "local_voice_unavailable")
