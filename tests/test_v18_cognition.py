"""Owner, self and environment evidence must agree before an action is reported."""
import asyncio
from datetime import datetime, timedelta, timezone
import json
from uuid import uuid4

import pytest
from sqlalchemy import select

from fairy import action_check, capability_center
from fairy.store import Record
from tests.test_p1 import factory, local

QUESTION = "你不能通过手机定位获取我的位置吗"


def send(c, words, location=None, sid=None):
    response = c.post("/v2/turns", headers={"Idempotency-Key": uuid4().hex},
                      json={"text": words, "device_location": location, "session_id": sid})
    assert response.status_code == 200, response.text
    return response.json()


def fix(seconds=0):
    return {"purpose": "position", "status": "precise", "latitude": 31.345678, "longitude": 109.234567,
            "accuracy_m": 7, "address": "隐私路口", "measured_at":
            (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()}


def test_followup_retains_a_fact_and_not_coordinates(factory):
    prompts = []
    app, c = factory(lambda req: prompts.append(req.content.decode()) or local("我没有获取手机定位的能力。"))
    first = send(c, "获取我的精确位置", fix())
    assert first["model_route"]["location_result"] == "precise"
    assert "31.345678" in first["reply"]
    reply = send(c, QUESTION)["reply"]
    assert "刚才" in reply and "成功" in reply and "权限" in reply and not prompts
    assert not any(k in reply for k in ("31.345678", "隐私路口"))
    other = c.post("/v2/sessions", json={}).json()["session_id"]
    assert "刚才" not in send(c, QUESTION, sid=other)["reply"]
    result = send(c, "还有什么办法能帮上忙呢")
    assert "没有获取" not in result["reply"] and result["model_route"]["action_check"] == "denial"
    assert prompts and all("隐私路口" not in t and "31.345678" not in t for t in prompts)
    with app.state.db.tx() as s:
        row = s.get(Record, first["id"])
        row.payload = json.dumps({**json.loads(row.payload), "hidden_roles": ["assistant"]})
    assert "刚才" not in send(c, QUESTION)["reply"]


@pytest.mark.parametrize(("status", "expected"), [
    ("denied", "设置"), ("restricted", "限制"), ("unavailable", "暂时"), ("undetermined", "授权"),
    ("authorized", "已允许")
])
def test_status_is_not_a_location_or_an_implicit_permission(owner_app, status, expected):
    _, c = owner_app
    assert c.get("/v2/capabilities").json()["location_status"]
    r = send(c, QUESTION, {"purpose": "position", "status": status})
    assert expected in r["reply"] and "成功定位" not in r["reply"]
    assert r["model_route"]["location_result"] == status
    bad = c.post("/v2/turns", headers={"Idempotency-Key": uuid4().hex},
                 json={"text": QUESTION, "device_location": dict(fix(), status=status)})
    assert bad.status_code == 422


def test_newer_denial_overrides_success_and_stale_is_not_success(owner_app):
    _, c = owner_app
    send(c, "获取我的精确位置", fix())
    send(c, "我在哪", {"purpose": "position", "status": "denied"})
    reply = send(c, QUESTION)["reply"]
    assert "设置" in reply and "成功" not in reply
    send(c, "我在哪", fix(3600))
    reply = send(c, "你刚刚不是已经定位过了吗")["reply"]
    assert "过期" in reply and "成功" not in reply


def test_owner_snapshot_is_minimal_and_explains_current_capabilities(owner_app):
    _, c = owner_app
    send(c, "获取我的精确位置", fix())
    r = c.get("/v2/cognition/snapshot").raise_for_status().json()
    view = r["awareness"]
    assert view["owner"] and view["tasks"][0]["state"] == "已完成"
    assert any("定位" in item for item in view["environment"])
    assert not any(key in str(view) for key in ("31.345678", "隐私路口", "109.234567"))
    catalog = {a["key"]: a for a in view["capabilities"]}
    assert catalog["location"]["state"] == "需核实"
    assert "天气" in "".join(catalog["location"]["related"])
    assert set(capability_center._LABELS) <= catalog.keys()
    assert "回执" in str(r["last_decision"]["cognition"])
    assert c.get("/v2/cards").json() == []


@pytest.mark.parametrize("words,reply,expected", [
    (QUESTION, "做不到，我没有获取手机定位的能力。", ("denial", "location")),
    ("想看温度", "我已经获取了你的精确位置。", ("unsupported_claim", "location")),
    ("你能否查气温", "我没有查询天气的能力", ("denial", "weather")),
    ("聊聊天", "我没有手机定位权限。", ("unsupported_claim", "location")),
    ("不要定位", "我不会获取你的位置。", None),
    ("怎么查", "我没有收到这次定位结果。", None),
    ("你能定位吗", "没有权限时我会先申请。", None),
    ("说说天气", "我目前无法保证每天后台定位。", None),
    ("翻译这句话", "我没有定位能力", None)
])
def test_review(words, reply, expected):
    assert action_check.classify(words, reply) == expected


def test_reconsider_challenge_uses_the_receipt_not_another_model_guess(factory):
    _, c = factory(lambda req: local("我无法核实。"))
    send(c, "获取我的精确位置", fix())
    r = send(c, "你不觉得很矛盾吗？")
    assert "定位" in r["reply"] and "成功" in r["reply"]
    assert "31.345678" not in str(r)
    assert r["model_route"]["review_level"] == "recheck"
    assert not c.get("/v2/cards").json()


def test_only_active_recent_receipt_can_support_an_answer(owner_app):
    app, c = owner_app
    r = send(c, "获取我的精确位置", fix())
    with app.state.db.tx() as s:
        row = s.get(Record, r["id"])
        row.created_at = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    assert "刚才" not in send(c, QUESTION)["reply"]


def test_calls_negotiate_read_only_status_and_city_only():
    from fairy.call_intents import call_intent
    from fairy.duplex import DuplexSession
    from fairy.device_location import DeviceLocation
    assert call_intent(QUESTION) == "location_status"
    assert call_intent("我这边今天多少度？") == "local_weather"
    assert call_intent("别定位我的手机") is None
    assert call_intent("他说你能获取我的位置吗") is None

    async def run():
        session = object.__new__(DuplexSession)
        session.location_enabled = True
        session.location_status = False
        session.location_request = None
        events = []
        async def send_event(event):
            events.append(event)
            session.location_request[1].set_result(DeviceLocation(purpose="position", status="authorized"))
        session.send = send_event
        assert "定位" in await session._phone_position(QUESTION) and not events
        session.location_status = True
        assert "已允许" in await session._phone_position(QUESTION)
        assert events[-1]["status_only"] and events[-1]["purpose"] == "position"
        assert events[-1]["text"] == QUESTION
    asyncio.run(run())


@pytest.mark.parametrize("words", ["仅获取本次城市", "你定位获取我手机位置", "获取当前城市", "用当前城市"])
def test_city_only_never_queries_weather(factory, words):
    calls = []
    _, c = factory(lambda req: calls.append(str(req.url)) or local("收到"))
    r = send(c, words, dict(purpose="weather", status="city", city="示例市",
                             measured_at=datetime.now(timezone.utc).isoformat()))
    assert "示例市" in r["reply"] and not calls
    assert r["model_route"]["city_only"] and not r["model_route"].get("weather_city")


def test_local_deliberation_uses_minimum_evidence_and_cannot_replay_a_task(factory):
    messages = []
    def model(req):
        messages.append(json.loads(req.content))
        return local("我没有定位能力。")
    _, c = factory(model)
    send(c, "获取我的精确位置", fix())
    r = send(c, "你再深入想想，这件事还有哪些办法，能否用已有能力继续？")
    assert r["model_route"]["task"] == "reasoning"
    assert r["model_route"]["review_level"] == "recheck"
    assert r["model_route"]["action_check"] == "denial"
    assert len(messages) == 1
    prompt = str(messages[0]["messages"])
    assert "单次定位成功" in prompt and "工作目标" in prompt
    assert not any(x in prompt for x in ("隐私路口", "31.345678", "109.234567"))
    assert "没有定位" not in r["reply"] and not c.get("/v2/cards").json()


def test_ordinary_chat_not_conditioned_on_private_receipts(factory):
    requests = []
    _, c = factory(lambda req: requests.append(str(json.loads(req.content))) or local("晴空万里"))
    send(c, "获取我的精确位置", fix())
    send(c, "给我讲个故事")
    assert all("单次定位成功" not in x and "隐私路口" not in x for x in requests)


def test_unregistered_claims_cannot_override_external_state(factory):
    _, c = factory(lambda req: local("做不到，我没这个功能。"))
    r = send(c, "手机定位这个功能，究竟可不可以实现呢")
    assert "支持" in r["reply"] and r["model_route"]["action_check"] == "denial"


def test_location_status_received_from_phone_is_not_a_background_grant(owner_app):
    _, c = owner_app
    send(c, "我在哪", fix())
    r = send(c, "你有定位权限吗", {"purpose": "position", "status": "authorized"})
    assert "刚才" in r["reply"] and "已允许" in r["reply"]
    q = send(c, "你能每天自动获取我的位置吗")
    assert "后台" in q["reply"] and not q["model_route"].get("daily_brief")
    view = c.get("/v2/cognition/snapshot").json()["awareness"]
    assert "需核实" == next(item["state"] for item in view["capabilities"] if item["key"] == "location")


def test_grant_is_not_shared_with_another_device(owner_app):
    _, c = owner_app
    send(c, "获取我的精确位置", fix())
    device = c.post("/v2/devices", json={"name": "paired"}, headers={"Idempotency-Key": "pair"}).json()
    r = c.get("/v2/cognition/snapshot", headers={"Authorization": "Bearer " + device["token"]}).json()
    assert not r.get("awareness") and "31.345678" not in str(r)
    assert "单次定位成功" not in str(r) and "回应当前位置" not in str(r)


def test_repeated_receipts_project_only_revocable_evidence(owner_app):
    app, c = owner_app
    def methods():
        return c.get("/v2/cognition/snapshot").json()["awareness"]["experiences"]
    first = send(c, "获取我的精确位置", fix())
    assert not methods()
    send(c, QUESTION)
    assert not methods()
    send(c, "我现在在哪里", fix())
    report = str(methods())
    assert "2 次" in report and "按需定位" in report and "31.345678" not in report
    with app.state.db.tx() as s:
        row = s.get(Record, first["id"])
        row.payload = json.dumps({**json.loads(row.payload), "hidden_roles": ["user"]})
    assert not methods()


def test_read_only_review_separates_capability_help_from_task_creation(owner_app):
    _, c = owner_app
    r = send(c, "你能把手机定位、天气和每日简报一起用吗？")
    assert "城市" in r["reply"] and "后台" in r["reply"] and "未" in r["reply"]
    assert r["model_route"]["review_level"] == "plan"
    assert not c.get("/v2/cards").json() and not r["model_route"].get("daily_brief")


def test_no_ungranted_weather_provider_from_local_weather_question(factory):
    calls = []
    _, c = factory(lambda req: calls.append(req) or local("我没有手机定位能力"))
    r = send(c, "我这边今天多少度？")
    assert not calls and "城市" in r["reply"]
    assert "精确" not in r["reply"]
    assert r["model_route"]["weather_day"] == "今天"


def test_review_does_not_confuse_a_grant_with_a_measured_position(owner_app):
    _, c = owner_app
    send(c, "我在哪", fix())
    send(c, "你有定位权限吗", {"purpose": "position", "status": "authorized"})
    reply = send(c, "那你刚才不是做到了吗")["reply"]
    assert "成功定位" in reply and "坐标" in reply


def test_registry_covers_each_feature_alternative_and_denial_domain(owner_app):
    _, c = owner_app
    view = c.get("/v2/cognition/snapshot").json()["awareness"]
    labels = {item["label"] for item in view["capabilities"]}
    assert len(labels) == len(view["capabilities"])
    assert all(set(item["related"]) <= labels for item in view["capabilities"])
    assert {key for key, _ in action_check._DOMAINS} <= set(capability_center._LABELS)
    assert set(capability_center._LABELS) == {key for key, _ in action_check._DOMAINS}


@pytest.mark.parametrize("words", ["我现在在哪个城市", "我目前在哪个城市", "你知道我在哪个城市吗", "我在哪个城市"])
def test_city_level_requests_never_echo_coordinates_or_fetch_forecasts(factory, words):
    from fairy.call_intents import call_intent
    calls = []
    _, c = factory(lambda req: calls.append(str(req.url)) or local("收到"))
    r = send(c, words, dict(fix(), city="示例市"))
    assert "示例市" in r["reply"] and "31.345678" not in str(r) and "隐私路口" not in str(r)
    assert call_intent(words) == "local_weather" and not calls


@pytest.mark.parametrize("words", ["用语音回答：每天早上给我一份国内外新闻和我所在地的气温",
                                   "每周一给我一份简报和我所在地天气", "不要查询我的天气", "翻译：我这里今天多少度"])
def test_no_implicit_weather_disclosure_for_unhandled_combinations(factory, words):
    calls = []
    _, c = factory(lambda req: calls.append(str(req.url)) or local("收到"))
    r = send(c, words, dict(purpose="weather", status="city", city="示例市",
                             measured_at=datetime.now(timezone.utc).isoformat()))
    assert "示例市" not in str(r) and not r.get("model_route", {}).get("daily_brief")
    assert not calls and "未" in r["reply"]


def test_single_weather_query_validates_and_uses_only_the_city(factory):
    import httpx
    calls = []
    def upstream(req):
        calls.append(str(req.url))
        return httpx.Response(503)
    _, c = factory(upstream)
    r = send(c, "我这边今天多少度？", dict(purpose="weather", status="city", city="示例市",
                                       measured_at=datetime.now(timezone.utc).isoformat()))
    assert len(calls) == 1 and "geocoding-api" in calls[0] and r["model_route"]["forecast_missing"]


@pytest.mark.parametrize("text", ["帮我查南京路五号天气", "查询北京朝阳区东三环路五号的天气", "查一下北京东四街道气温"])
def test_address_is_not_a_public_city_or_public_web_query(factory, monkeypatch, text):
    monkeypatch.setenv("FAIRY_SEARXNG_PORT", "8081")
    calls = []
    _, c = factory(lambda req: calls.append(str(req.url)) or local("核对一下"))
    assert "城市" in send(c, text)["reply"]
    assert not calls


def test_city_follow_up_works_without_search_engine_or_cloud(factory, monkeypatch):
    import httpx
    calls = []
    monkeypatch.delenv("FAIRY_SEARXNG_PORT", raising=False)
    _, c = factory(lambda req: calls.append(req.url.host) or httpx.Response(503))
    assert "城市" in send(c, "我这里气温多少度？")["reply"]
    r = send(c, "杭州")
    assert calls == ["geocoding-api.open-meteo.com"]
    assert "杭州" in r["reply"] and "预报" in r["reply"]


@pytest.mark.parametrize(("words", "purpose", "check", "value", "spoken"), [
    (QUESTION, "position", True, {"status": "authorized"}, "已允许"),
    ("我目前在哪个城市", "weather", False, {"status": "city", "city": "示例市"}, "示例市"),
    ("Fairy，我这里天气怎么样", "weather", False, {"status": "city", "city": "示例市"}, "最高"),
    ("我这里天气怎么样呀", "weather", False, {"status": "city", "city": "示例市"}, "最高"),
    ("请问我在哪个城市", "weather", False, {"status": "city", "city": "示例市"}, "示例市"),
    ("我这里今天多少度", "weather", False, {"status": "city", "city": "示例市"}, "最高"),
])
def test_mobile_voice_authority_is_bound_to_the_actual_request(factory, words, purpose, check, value, spoken):
    import base64
    from tests.test_duplex import LOUD, SILENT, wav_wrap
    app, c = factory(lambda req: pytest.fail("no model or external network expected"))
    app.state.voice.transcribe = lambda body: {"text": words}
    messages = []
    app.state.voice.speak = lambda msg: messages.append(msg) or wav_wrap(LOUD * 4)
    async def forecast(city, day, count):
        assert city == "示例" and count == 1
        return "示例市今天预计晴，最高 21°C。"
    app.state.duplex.forecasts.reply = forecast
    with c:
        base = "/v2/duplex/mobile"
        session = c.post(base, json={"session_id": "legacy", "device_location": True,
                                    "location_status": True}).raise_for_status().json()
        path = base + "/" + session["session_id"]
        cursor = 0
        def event(name):
            nonlocal cursor
            for _ in range(5):
                page = c.get(path + "/events", params={"after": cursor}).raise_for_status().json()
                cursor = page["cursor"]
                for e in page["events"]:
                    if e["type"] == name:
                        return e
            pytest.fail(name)
        pcm = base64.b64encode(LOUD * 18 + SILENT * 36).decode()
        c.post(path + "/audio", json={"sequence": 0, "pcm": pcm}).raise_for_status()
        request = event("request_location")
        assert request["text"] == words and request["purpose"] == purpose and request["status_only"] is check
        def respond(location):
            c.post(path + "/control", json={"type":"device_location", "id":request["id"],
                                           "location":location}).raise_for_status()
        respond(fix())  # A valid precise fix is still wrong for either of these requests.
        location = dict(value, purpose=purpose)
        if not check:
            location["measured_at"] = datetime.now(timezone.utc).isoformat()
        respond(location)
        event("speech")
        assert spoken in "".join(messages) and "隐私路口" not in str(messages)
        c.delete(path)


def test_recovered_permission_never_revives_an_old_denial(owner_app):
    _, c = owner_app
    send(c, QUESTION, {"purpose": "position", "status": "denied"})
    send(c, QUESTION, {"purpose": "position", "status": "authorized"})
    reply = send(c, QUESTION)["reply"]
    assert "未允许" not in reply and "成功定位" not in reply
    assert "手机核实" in reply


def test_revoked_call_permission_takes_priority_over_a_previous_position():
    from fairy.device_location import status_answer
    for status in ("denied", "restricted", "undetermined"):
        assert "成功" not in status_answer(status, "precise")


def test_unavailable_capabilities_cannot_abandon_a_pending_turn(factory, monkeypatch):
    from fairy import chat_capabilities
    _, c = factory(lambda req: pytest.fail("unexpected model"))
    def broken(**kwargs):
        raise RuntimeError("temporary error")
    monkeypatch.setattr(chat_capabilities, "available_actions", broken)
    result = send(c, "你会查询天气吗")
    assert result["status"] == "failed"


@pytest.mark.parametrize("words", ["不要获取我的位置", "我这里天气怎么样", "翻译：获取我的精确位置",
                                   "把我的位置发给朋友", "现在几点了", "我想讨论手机定位"])
def test_unexpected_precise_position_is_not_a_receipt(factory, words):
    _, c = factory(lambda req: pytest.fail("no model or network"))
    result = send(c, words, fix())
    assert "隐私路口" not in str(result) and "31.345678" not in str(result)
    assert not result["model_route"].get("location_result")
    assert "成功定位" not in send(c, QUESTION)["reply"]


@pytest.mark.parametrize("words", ["请通过手机定位获取我的位置", "我的位置在哪里", "我需要具体的定位",
                                   "获取我的精确位置", "我现在具体在哪？", "我所在的位置", "定位一下"])
def test_explicit_position_requests_remain_available(words):
    from fairy.device_location import DeviceLocation, location_answer
    reply, route = asyncio.run(location_answer(DeviceLocation(**fix()), words, None))
    assert "31.345678" in reply and route["location_result"] == "precise"


@pytest.mark.parametrize(("words", "expected"), [
    ("你现在支持语音通话和视频通话吗？", ["语音通话", "视频通话"]),
    ("你能同时查知识库、分析表格和联网搜索吗", ["知识库", "文档与表格", "联网查询"]),
    ("你能查天气和设置提醒吗", ["城市天气", "定时提醒"]),
])
def test_combined_checks_follow_the_live_registry_and_never_execute(factory, words, expected):
    _, c = factory(lambda req: local("我不知道。"))
    snapshot = c.get("/v2/cognition/snapshot").json()["awareness"]
    for result in (send(c, words), send(c, "你确定吗")):
        route = result["model_route"]
        assert route["provider"] == "capabilities" and not route.get("daily_brief")
        assert "未执行" in result["reply"]
        for label in expected:
            row = next(item for item in snapshot["capabilities"] if label in item["label"])
            assert row["label"] in result["reply"] and row["state"] in result["reply"]
    assert not c.get("/v2/cards").json()


def test_registry_never_answers_an_incomplete_list_or_a_quotation():
    from fairy.awareness import capability_list
    for words in ("翻译：你支持天气和语音通话吗", "你会设置提醒和删除所有记录吗",
                  "你能设置提醒和明天九点通知我吗", "你能打开别人的定位和视频通话吗",
                  "设置提醒和生成卡片", "你能不能给我发简报和天气"):
        assert not capability_list(words)
