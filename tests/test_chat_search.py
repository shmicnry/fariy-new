import json

import httpx
from fastapi.testclient import TestClient

from fairy.app import create_app
from tests.db import postgres_url


def test_explicit_web_chat_is_query_only_and_replayable(tmp_path, monkeypatch):
    monkeypatch.setenv("FAIRY_SEARXNG_PORT", "8081")
    sent = []

    def upstream(request):
        if request.url.host == "geocoding-api.open-meteo.com":
            return httpx.Response(503)
        if request.url.path == "/api/chat":
            if "answer" in json.loads(request.content)["format"]["properties"]:
                return httpx.Response(200, json={"message": {"content": json.dumps(
                    {"answer": "整理后的回答。", "sources": [1]})}})
            return httpx.Response(200, json={"message": {"content": json.dumps(
                {"keywords": ["SwiftUI", "文档"], "public": True}
            )}})
        assert request.url.host == "127.0.0.1" and request.url.path == "/search"
        sent.append(request.url.params["q"])
        return httpx.Response(200, json={"results": [{"title": "公开来源", "content": "公开摘要",
                                                       "url": "https://example.org/result"}]})

    with TestClient(create_app(postgres_url(tmp_path), token="t", transport=httpx.MockTransport(upstream))) as c:
        c.headers["Authorization"] = "Bearer t"
        sid = c.post("/v2/sessions", json={"title": "私人项目编号 Secret123"}).json()["session_id"]

        def send(text, key, stream=False):
            response = c.post("/v2/turns" + ("/stream" if stream else ""), json={
                "text": text, "session_id": sid, "routing": "local_only"
            }, headers={"Idempotency-Key": key})
            assert response.status_code == 200
            return json.loads(response.text.splitlines()[-1])["turn"] if stream else response.json()

        missing_city = send("帮我查询今天天气", "a")
        assert "城市" in (missing_city["reply"] or "") and not sent
        first = send("上海", "b", stream=True)
        assert first["status"] == "completed" and "https://example.org/result" in first["reply"]
        assert send("上海", "b")["id"] == first["id"]
        send("帮我查上海今天天气", "c")
        result = send("请联网查一下 SwiftUI 文档", "d")
        assert result["reply"].startswith("整理后的回答。") and "公开摘要" not in result["reply"]
        assert sent == ["上海 今天 天气", "上海 今天 天气", "SwiftUI 文档"]
        private = send("帮我上网搜索我的账号 alice@example.com", "e")
        assert private["status"] == "completed" and len(sent) == 3


def test_unsafe_terms_and_lookup_failures_do_not_escape_as_model_answers(tmp_path, monkeypatch):
    monkeypatch.setenv("FAIRY_SEARXNG_PORT", "8081")
    sent = []

    def upstream(req):
        if req.url.host == "geocoding-api.open-meteo.com":
            return httpx.Response(503)
        if req.url.path == "/api/chat":
            return httpx.Response(200, json={"message": {"content": json.dumps(
                {"public": True, "keywords": ["不在提问中的关键词"]}
            )}})
        sent.append(req.url.params["q"])
        return httpx.Response(503)

    with TestClient(create_app(postgres_url(tmp_path), token="t", transport=httpx.MockTransport(upstream))) as c:
        c.headers["Authorization"] = "Bearer t"
        for n, text in enumerate(["不要联网查上海天气", "帮我上网搜公开资料但不要联网", "请联网搜索某个研究主题",
                                  "联网查询联系电话13800000000", "帮我查上海今天天气"]):
            turn = c.post("/v2/turns", json={"text": text}, headers={"Idempotency-Key": str(n)}).json()
            assert turn["status"] == "completed" and turn["reply"]
            if "不要联网" in text:
                assert "留在本机" in turn["reply"]
        assert "暂时不可用" in turn["reply"]
        assert sent == ["上海 今天 天气"]


def test_weather_questions_return_dated_forecast_without_command(tmp_path, monkeypatch):
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    monkeypatch.setenv("FAIRY_SEARXNG_PORT", "8081")
    today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    requests = []

    def upstream(req):
        requests.append(req.url.host)
        if req.url.host == "geocoding-api.open-meteo.com":
            city = req.url.params["name"]
            return httpx.Response(200, json={"results": [{"name": city + "市", "feature_code": "PPLA",
                "latitude": 39.6, "longitude": 109.8, "timezone": "Asia/Shanghai"}]})
        if req.url.host == "api.open-meteo.com":
            return httpx.Response(200, json={"timezone": "Asia/Shanghai", "daily": {
                "time": [today.isoformat(), (today + timedelta(days=1)).isoformat()],
                "weather_code": [2, 71], "temperature_2m_min": [-8, -10], "temperature_2m_max": [1, -2]}})
        return httpx.Response(503)

    with TestClient(create_app(postgres_url(tmp_path), token="t", transport=httpx.MockTransport(upstream))) as c:
        c.headers["Authorization"] = "Bearer t"
        for key, question, required in [("s", "帮我查上海今天天气", "多云"), ("e", "鄂尔多斯的天气", "多云"),
                                         ("m", "鄂尔多斯明天天气", "雪")]:
            turn = c.post("/v2/turns", json={"text": question}, headers={"Idempotency-Key": key}).json()
            assert required in (turn["reply"] or "") and "°C" in turn["reply"]
            assert "公开网页搜索结果" not in turn["reply"]
        assert requests.count("api.open-meteo.com") == 2


def test_stale_forecast_is_never_presented_as_today():
    from fairy.weather import CityForecasts
    old = {"timezone": "Asia/Shanghai", "daily": {"time": ["2020-01-01"],
           "weather_code": [0], "temperature_2m_min": [1], "temperature_2m_max": [2]}}
    assert CityForecasts.format("上海", "今天", old, 31, 121) is None


def test_five_day_weather_stream_delivers_forecasts_and_saves_reply(tmp_path, monkeypatch):
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    monkeypatch.setenv("FAIRY_SEARXNG_PORT", "8081")
    today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    days = [today + timedelta(days=i) for i in range(7)]
    upstream_calls = []

    def upstream(req):
        upstream_calls.append(req.url.host)
        if req.url.host == "geocoding-api.open-meteo.com":
            assert req.url.params["name"] == "合肥"
            return httpx.Response(200, json={"results": [{"name": "合肥市", "feature_code": "PPLA",
                "latitude": 31.82, "longitude": 117.23}]})
        if req.url.host == "api.open-meteo.com":
            count = int(req.url.params["forecast_days"])
            return httpx.Response(200, json={"timezone": "Asia/Shanghai", "daily": {
                "time": [d.isoformat() for d in days[:count]], "weather_code": [2] * count,
                "temperature_2m_min": list(range(count)), "temperature_2m_max": list(range(10, 10 + count))}})
        return httpx.Response(503)

    with TestClient(create_app(postgres_url(tmp_path), token="t", transport=httpx.MockTransport(upstream))) as c:
        c.headers["Authorization"] = "Bearer t"
        sid = c.post("/v2/sessions", json={"title": "预报测试"}).json()["session_id"]

        def send(question, key):
            response = c.post("/v2/turns/stream", json={"text": question, "session_id": sid, "routing": "local_only"},
                              headers={"Idempotency-Key": key})
            return json.loads(response.text.splitlines()[-1])["turn"]

        turn = send("合肥未来五天天气咋样", "phone")
        assert turn["status"] == "completed" and turn["model_route"]["provider"] == "open-meteo"
        reply = turn["reply"]
        assert "合肥" in reply and "Open-Meteo" in reply
        for i, day in enumerate(days[:5]):
            assert any(f"{day.month}月{day.day}日" in row and f"{i}°C" in row and f"{i + 10}°C" in row
                       for row in reply.splitlines())
        messages = c.get(f"/v2/sessions/{sid}/messages").json()
        assert any(m["role"] == "assistant" and m["content"] == reply for m in messages)
        assert send("合肥未来五天天气咋样", "phone")["id"] == turn["id"]
        assert "城市" in send("请查一下未来５天的天气预报怎么样？", "where")["reply"]
        assert send("合肥", "city")["reply"] == reply
        assert send("未来5天合肥的天气怎么样？", "reverse")["reply"] == reply
        assert "未来7天" in send("查合肥未来一周天气", "week")["reply"]
        assert "1 至 7 天" in send("合肥未来十天天气", "limit")["reply"]
        assert upstream_calls == ["geocoding-api.open-meteo.com", "api.open-meteo.com"]


def test_weather_followups_reuse_only_the_active_public_forecast(tmp_path, monkeypatch, record_mobile_call):
    from fairy.weather import CityForecasts

    monkeypatch.setenv("FAIRY_SEARXNG_PORT", "8081")
    lookups = []

    async def forecast(self, city, day, count=1):
        lookups.append((city, day, count))
        return f"{city} {day} {count} 天预报"

    monkeypatch.setattr(CityForecasts, "reply", forecast)
    with TestClient(create_app(postgres_url(tmp_path), token="t")) as c:
        c.headers["Authorization"] = "Bearer t"
        topic, other = [c.post("/v2/sessions", json={"title": name}).json()["session_id"]
                        for name in ("出行", "另一个话题")]

        def send(question, key, session=topic):
            response = c.post("/v2/turns/stream", json={"text": question, "session_id": session},
                              headers={"Idempotency-Key": key})
            return json.loads(response.text.splitlines()[-1])["turn"]

        send("上海今天天气", "forecast")
        record_mobile_call(c, topic)
        assert "上海 明天" in (send("那明天呢？", "next-day")["reply"] or "")
        assert "合肥 明天" in (send("那合肥呢？", "next-city")["reply"] or "")
        send("明天呢", "other-topic", other)
        send("你能干啥呢", "switch-topic")
        send("那后天呢", "not-weather")
        assert lookups == [("上海", "今天", 1), ("上海", "明天", 1), ("合肥", "明天", 1)]
