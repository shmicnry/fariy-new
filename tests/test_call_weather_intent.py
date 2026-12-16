"""Spoken local weather requests may use a city, never precise coordinates."""
import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest

from fairy.call_intents import call_intent, call_phrase
from fairy.device_location import DeviceLocation, asks_local_weather, location_answer


@pytest.mark.parametrize("words", [
    "帮我查一下我当前所在位置的气温。",
    "請幫我查詢一下，我當前所在位置的氣溫。",
    "Fairy，請你幫我查下，我現在所在的位置的溫度。",
    "能不能帮我看一下我现在所处位置的天气？",
    "你能帮我查一下，我所在位置的气温吗？",
    "我想知道当前我所在的地方气温是多少。",
    "我現在所處的地方幾度？",
    "我目前所在城市的温度是多少度呢？",
    "当前所在位置今天气温怎么样？",
    "我现在的位置有多少度？",
    "我所在的城市明天天氣怎麼樣？",
    "我 這 邊 今 天 多 少 度？",
    "我當前所在位置的氣溫",
    "你幫我查一下我現在所在的地方溫度",
    "我现在所在的位置今天气温是多少",
    "我所在位置多少度",
    "当前所在位置气温",
    "我这里的气温是多少呀",
    "請問我目前所在位置的氣溫是多少度？",
    "Fairy，我所在的地方，現在幾度？",
    "我現在所在的位置是幾度",
    "我当前所在这个地方气温多少",
    "我这儿现在的气温是多少度啊",
    "我当前所在的位置的气温是多少摄氏度",
    "请告诉我，我现在这个位置的气温是多少",
    "我現在所在位置的氣溫是幾攝氏度",
    "我目前所在的這個地方的氣溫是幾度",
])
def test_local_temperature_request_uses_weather_not_precise_location(words):
    assert call_intent(words) == "local_weather"
    assert asks_local_weather(call_phrase(words))


@pytest.mark.parametrize("words", [
    "鄂爾多斯", "鄂尔多斯气温", "幫我查鄂爾多斯的天氣",
    "我现在在鄂尔多斯，气温多少度", "帮我查一下北京所在位置的气温",
    "你会查天气吗", "你能查询我当前所在位置的气温吗",
    "你有获取我所在位置气温的能力吗", "不要查我所在位置的气温",
    "翻译：帮我查一下我当前所在位置的气温", "每天给我发我所在地的天气",
    "帮我查一下她当前所在位置的气温", "我手机现在的温度是多少",
    "气温", "温度", "多少度", "我的温度", "我現在的體溫是多少",
])
def test_no_implicit_location_for_named_cities_capability_checks_or_unrelated_speech(words):
    assert call_intent(words) is None
    assert not asks_local_weather(call_phrase(words))


@pytest.mark.parametrize("words,expected", [
    ("你能獲取我當前的位置嗎？", "location_status"),
    ("查一下我当前所在的位置", "phone_position"),
    ("我现在所在的城市", "local_weather"),
])
def test_weather_does_not_swallow_location_or_city_only_requests(words, expected):
    assert call_intent(words) == expected
    assert not asks_local_weather(call_phrase(words))


def test_asr_weather_reply_verifies_same_question_and_sends_only_city():
    words = "請幫我查詢一下，我當前所在位置後天的氣溫。"
    location = DeviceLocation(purpose="weather", status="city", city="鄂尔多斯",
                              measured_at=datetime.now(timezone.utc))
    forecasts = AsyncMock()
    forecasts.reply.return_value = "后天预报"
    answer, route = asyncio.run(location_answer(location, call_phrase(words), forecasts))
    assert answer == "后天预报" and route["weather_day"] == "后天"
    forecasts.reply.assert_awaited_once_with("鄂尔多斯", "后天", 1)
