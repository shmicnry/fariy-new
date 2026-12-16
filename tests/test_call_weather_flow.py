"""City follow-ups stay in one mobile call and never require coordinates."""
import asyncio
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace

from fairy.duplex import DuplexSession, _spoken_city
from fairy.call_intents import call_phrase


def test_recognized_city_variants_are_scoped_to_weather():
    request = ("今天", 1, True)
    for phrase in ("赫尔多斯", "我在俄爾多斯", "厄尔多斯史", "是鄂爾多斯市", "偶尔多斯", "二多斯", "二多絲"):
        assert _spoken_city(call_phrase(phrase), None) is None
        assert _spoken_city(call_phrase(phrase), (float("inf"), request)) == ("鄂尔多斯", request)
    for phrase in ("是俄羅斯", "不要查鄂尔多斯", "去鄂尔多斯", "用我家地址", "鄂尔多斯市某街道"):
        assert _spoken_city(call_phrase(phrase), (float("inf"), request)) is None
    assert _spoken_city("我现在在鄂尔多斯，气温多少度", None) == ("鄂尔多斯", request)
    assert _spoken_city("鄂尔多斯今天多少度", None) == ("鄂尔多斯", ("今天", 1, False))
    assert _spoken_city("鄂尔多斯现在多少度", None) == ("鄂尔多斯", request)


def test_city_and_temperature_in_spoken_word_order():
    for words in ("二多丝的气温现在是多少？", "二多斯现在多少度", "俄爾多斯是現在多少度",
                  "厄尔多斯时现在多少度", "幫我查一下二耳朵絲現在多少度", "请问上海的气温现在是多少度"):
        city = "上海" if "上海" in words else "鄂尔多斯"
        assert _spoken_city(call_phrase(words), None) == (city, ("今天", 1, True)), words
    assert _spoken_city("俄罗斯的气温现在是多少", None) == (None, ("今天", 1, True))
    assert _spoken_city("二多丝今天的天气", None) == ("鄂尔多斯", ("今天", 1, False))
    for words in ("我手机的温度现在是多少", "体温现在多少度", "你会查天气吗", "不要查北京的气温",
                  "翻译北京的天气", "别查二多斯的天气", "每天发北京的天气", "问她北京现在多少度"):
        assert _spoken_city(call_phrase(words), None) is None, words


def test_voice_does_not_reuse_a_text_chat_weather_request(owner_app, monkeypatch):
    from fairy.weather import CityForecasts

    seen = []

    async def daily(self, city, day, count=1):
        seen.append(city)
        return "示例天气"

    monkeypatch.setattr(CityForecasts, "reply", daily)
    runtime = owner_app[0].state.duplex

    async def run():
        opts = dict(session_id="legacy", routing="local_only", owner_chat=True)
        await runtime.run_turn("上海今天天气", "text-weather", **opts)
        assert seen == ["上海"]
        await runtime.run_turn("北京", "fresh-call", call_only=True, perception_channel="audio", **opts)
        assert seen == ["上海"]
    asyncio.run(run())


def test_incomplete_or_remote_transcripts_cannot_trigger_weather(owner_app):
    async def run():
        async def send(event):
            assert event["type"] == "state"

        call = DuplexSession(SimpleNamespace(send_json=send), owner_app[0].state.duplex, "topic",
                             dict(owner_chat=True, call_only=True), device_location=True, location_status=True)
        turns = []
        call._start_turn = lambda text, **kw: turns.append(text)
        try:
            for words in ("我这里的气温", "二多丝的气温现在是多少", "二多斯"):
                for truncated in (True, False):
                    async def asr(audio):
                        return dict(text=words, provider="local_whisper" if truncated else "remote")
                    call._transcribe = asr
                    call.weather_pending = (float("inf"), ("今天", 1, True))
                    await call._process(b"", dict(event="speech_end", truncated=truncated))
                    assert not turns and not call.weather_pending
        finally:
            call.close()
    asyncio.run(run())


def test_mobile_temperature_location_and_city_followup(owner_app):
    async def run():
        requests, spoken, actual, forecasts, ordinary = [], [], [], [], []
        now = datetime.now(timezone.utc)
        async def send(event):
            if event["type"] != "request_location":
                assert event["type"] not in ("error", "request_frame")
                return
            requests.append(event)
            assert event["purpose"] == "weather" and not event["status_only"]
            # Never accept a position fix in place of a city.
            await call.handle_json(dict(type="device_location", id=event["id"],
                                        location=dict(purpose="position", status="denied")))
            await call.handle_json(dict(type="device_location", id=event["id"], location=fix))

        async def deliver(item, *args):
            spoken.append(item["reply"])

        async def temperature(city):
            actual.append(city)
            return None if city == "北京" else f"{city}现在是零下三度。"

        async def daily(city, day, count):
            forecasts.append((city, day, count))
            return f"{city}{day}预报为晴。\n\n[预报来源：示例]"

        async def voice(text, *args, **kwargs):
            ordinary.append(text)
            return dict(id="text", reply="普通对话")

        def session(enabled=True):
            c = DuplexSession(SimpleNamespace(send_json=send), owner_app[0].state.duplex, "topic",
                              dict(owner_chat=True, routing="local_only", call_only=True),
                              device_location=enabled, location_status=enabled)
            c.runtime.forecasts = SimpleNamespace(current_temperature=temperature, reply=daily)
            c._deliver_reply = deliver
            c.runtime.run_turn = voice
            return c

        async def say(text):
            await call._turn_body(text, "audio", call.scene.generation)
            return spoken[-1]

        query = "帮我查一下我当前所在位置的气温"
        call = session()
        try:
            assert "鄂尔多斯" in await say("二多丝的气温现在是多少？")
            assert "城市" in await say("陌生地名的气温现在是多少")
            assert call.weather_pending and actual == ["鄂尔多斯"]
            assert "鄂尔多斯" in await say("二多斯")
            assert not call.weather_pending and actual == ["鄂尔多斯"] * 2
            assert not ordinary and not forecasts and not requests
            actual.clear()
            fix = dict(purpose="weather", status="denied")
            answer = await say(query)
            assert requests[-1]["text"] == query and "城市" in answer and not actual
            assert "鄂尔多斯" in await say("我在鄂爾多斯市。")
            assert actual == ["鄂尔多斯"] and not forecasts and len(requests) == 1
            assert await say("鄂尔多斯") == "普通对话"
            assert "鄂尔多斯" in await say("查一下鄂尔多斯现在的气温")
            assert "鄂尔多斯" in await say("鄂尔多斯现在多少度？")
            assert len(requests) == 1 and actual == ["鄂尔多斯"] * 3
            fix = dict(purpose="weather", status="city", city="上海市", measured_at=now.isoformat())
            assert "上海" in await say(query)
            assert actual[-1] == "上海" and not forecasts
            fix["measured_at"] = (now - timedelta(minutes=10)).isoformat()
            assert "过期" in await say(query)
            assert len(actual) == 4
            assert "气温" in await say("是北京。")
            assert actual[-1] == "北京" and not forecasts
            fix = dict(purpose="weather", status="unavailable")
            await say("我这里明天天气怎么样")
            assert "预报为晴" in await say("鄂尔多斯")
            assert forecasts == [("鄂尔多斯", "明天", 1)] and "来源" not in spoken[-1]
            await say(query)
            assert await say("换个话题") == "普通对话"
            assert await say("是鄂尔多斯") == "普通对话"
            await say(query)
            assert await say("我在鄂尔多斯市某路九号") == "普通对话"
            assert len(actual) == 5
            await say(query)
            assert call.weather_pending
            call.weather_pending = (0, call.weather_pending[1])
            assert await say("鄂尔多斯") == "普通对话"
        finally:
            call.close()
        assert not call.weather_pending
        # New call, no pending city carried over. Explicit city works without sensors.
        call = session(enabled=False)
        total = len(requests)
        try:
            assert await say("鄂尔多斯") == "普通对话"
            assert "城市" in await say(query)
            assert "鄂尔多斯" in await say("鄂尔多斯市")
            await call.handle_json(dict(type="camera_mode", generation=1, lens="back", watch="natural", enabled=True))
            assert "鄂尔多斯" in await say("鄂尔多斯气温")
            assert len(requests) == total
        finally:
            call.close()
    asyncio.run(run())
