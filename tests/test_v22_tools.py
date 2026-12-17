"""A new local instrument must work without teaching the chat router its name."""
import asyncio
import json
import re
from uuid import uuid4

import pytest

from fairy import read_tools as tools
from fairy.store import Record
from tests.test_p1 import factory, post
from tests.test_language_tools import plan
from tests.test_v18_cognition import send


def instrument(app, *, direct=True, source=None, subject=None, family="meter"):
    calls, state = [], {"allowed": True, "first": None, "second": 17}
    subject = subject or "刻度" + uuid4().hex[:5]
    key = "probe_" + uuid4().hex[:6]

    def probe(name):
        async def read(arg):
            calls.append((name, arg))
            return state[name]
        return tools.Method(name, name + "读数", read, lambda: state["allowed"])

    spec = tools.Tool(key, subject + "测量", family, "本地读数", source or (probe("first"), probe("second")),
                      intent=re.compile("读取(?P<subject>" + subject + ")"), direct=direct)
    app.state.read_tools.add(spec)
    return spec, subject, calls, state


def mind(c):
    return c.get("/v2/cognition/snapshot").raise_for_status().json()["awareness"]


def test_runtime_tool_in_directory_chat_and_audio(owner_app):
    app, c = owner_app
    tool, word, calls, _ = instrument(app)
    entry = next(x for x in mind(c)["capabilities"] if x["key"] == tool.key)
    assert entry["label"] == tool.label and "本地" in entry["detail"]
    assert tool.label in send(c, f"你支持{tool.label}吗")["reply"] and not calls
    for voice in [False, True]:
        q = "读取" + word
        result = (asyncio.run(app.state.duplex.run_turn(q, uuid4().hex, routing="local_only",
                  owner_chat=True, call_only=True, perception_channel="audio")) if voice else send(c, q))
        assert "17" in result["reply"]
        assert result["model_route"]["tools"] == [tool.key]
    assert calls == [("first", word), ("second", word)] * 2
    assert not app.state.service.list("model_invocation")
    # A call does not train the owner history.
    assert sum(row["successes"] for row in mind(c)["methods"]) == 1


def test_unknown_plan_from_model_must_be_currently_offered_and_grounded(factory):
    request, step = [], {}
    def model(r):
        request.append(json.loads(r.content))
        return plan([step.copy()], reply="未核实")
    app, c = factory(model)
    spec, word, calls, state = instrument(app, direct=False)
    step.update(tool=spec.key, subject=word)
    answer = send(c, "读取" + word)
    assert spec.key in json.dumps(request[-1]) and "17" in answer["reply"]
    calls.clear()
    for wrong in ["读取无关数据", "不要读取" + word, "翻译读取" + word, "发送读取" + word]:
        send(c, wrong)
    step.update(subject="错误")
    send(c, "读取" + word)
    step.update(subject=word, tool="unknown_tool")
    send(c, "读取" + word)
    step.update(tool=spec.key)
    state["allowed"] = False
    send(c, "读取" + word)
    assert not calls


def test_experience_transfer_idempotence_revocation_and_forget(owner_app):
    app, c = owner_app
    spec, word, calls, _ = instrument(app)
    _, other, _, _ = instrument(app, source=spec.methods)
    for i in range(2):
        key = uuid4().hex
        original = post(c, "turns", {"text":"读取" + word}, key).json()
        assert post(c, "turns", {"text":"读取" + word}, key).json()["id"] == original["id"]
    assert len(calls) == 4
    rows = mind(c)["methods"]
    assert len(rows) == 2 and word not in str(rows)
    failed = next(x for x in rows if x["failures"] == 2)
    assert failed["state"] == "已暂停"
    active = next(x for x in rows if x["successes"] == 2)
    calls.clear()
    send(c, "读取" + other)
    assert calls == [("second", other)]
    def forget(item):
        return c.post("/v2/cognition/methods/" + item["id"],json={"action":"forget","revision":item["revision"]})
    assert forget(active).status_code == 409
    for item in mind(c)["methods"]:
        assert forget(item).json() == {"ok": True}
    assert not mind(c)["methods"]
    calls.clear()
    send(c, "读取" + other)
    assert calls == [("first", other), ("second", other)]


def test_revoked_source_and_expiry(owner_app):
    app, c = owner_app
    spec, word, calls, state = instrument(app)
    row = send(c, "读取" + word)
    assert len(mind(c)["methods"]) == 2
    with app.state.db.tx() as s:
        source = s.get(Record, row["id"])
        source.payload = json.dumps({**json.loads(source.payload), "hidden_roles":["user"]})
    assert mind(c)["methods"] == []
    state["allowed"] = False
    calls.clear()
    reply = send(c, "读取" + word)["reply"]
    assert "核实" in reply and not calls and not mind(c)["methods"]
    assert any(r["key"] == spec.key and r["state"] == "暂不可用" for r in mind(c)["capabilities"])


def test_only_requested_public_read_can_dispatch(owner_app):
    app,c = owner_app
    _, word, calls, _ = instrument(app)
    for prefix in ["不要", "翻译", "如果", "发送", "转述", "替他", "帮我删除后"]:
        send(c, prefix + "读取" + word)
    assert not calls and not mind(c)["methods"]


def test_failure_and_capability_are_separate(owner_app):
    app, c = owner_app
    tool, word, calls, state = instrument(app)
    state["second"] = None
    result = send(c, "读取" + word)
    assert "核实" in result["reply"] and "已执行" not in result["reply"]
    assert all(x["successes"] == 0 for x in mind(c)["methods"])
    assert len(calls) == 2 and not c.get("/v2/cards").json()
    assert "暂不可用" not in send(c, f"你支持{tool.label}吗")["reply"]



def test_local_resource_read_and_fallback(owner_app, monkeypatch):
    from fairy import host_readings
    app, c = owner_app
    seen = []
    def missing(*_):
        raise OSError("not published")
    def fallback(path, metric):
        seen.append(metric)
        return {"free": 8.5, "total": 128}[metric]
    monkeypatch.setattr(host_readings, "primary", missing)
    monkeypatch.setattr(host_readings, "fallback", fallback)
    for phrase, expected in [("你的磁盘还剩多少空间", "8.5"), ("Mac mini 的磁盘总容量是多少", "128")]:
        r = send(c, phrase)
        assert expected in r["reply"] and "GiB" in r["reply"] and "not published" not in r["reply"]
    assert seen == ["free", "total"]
    assert sum(item["successes"] for item in mind(c)["methods"]) == 2
    assert not app.state.service.list("model_invocation")


def test_real_local_metrics_on_isolated_volume(tmp_path):
    from fairy import host_readings
    for reader in [host_readings.primary, host_readings.fallback]:
        assert 0 <= reader(tmp_path, "free") <= reader(tmp_path, "total")


def test_pause_recovery_and_host_boundaries(owner_app, monkeypatch):
    from datetime import UTC, datetime, timedelta
    from fairy import method_memory
    app, c = owner_app
    _, word, calls, state = instrument(app)
    state["second"] = None
    for _ in range(2):
        send(c, "读取" + word)
    assert len(calls) == 4
    calls.clear()
    state["first"] = 23
    send(c, "读取" + word)
    assert not calls
    class Clock(datetime):
        delta = timedelta(minutes=16)
        @classmethod
        def now(cls, tz=UTC):
            return datetime.now(tz) + cls.delta
    monkeypatch.setattr(method_memory, "datetime", Clock)
    assert "23" in send(c, "读取" + word)["reply"]
    Clock.delta = timedelta(days=31)
    assert mind(c)["methods"] == []


def test_overlap_and_multi_step_plan_cannot_trigger_partial_read(owner_app):
    app, c = owner_app
    tool, word, calls, _ = instrument(app)
    from dataclasses import replace
    app.state.read_tools.add(replace(tool, key="overlap",label="备选读数"))
    send(c, "读取" + word)
    assert not calls
    for words in ("你可以查询磁盘总容量吗", "你能查看磁盘总容量吗"):
        assert "磁盘总容量" in send(c, words)["reply"]
    for name in ["capability","conditions","weather","not.a.tool",tool.key]:
        with pytest.raises(ValueError):
            app.state.read_tools.add(replace(tool,key=name, label="新工具"))


def test_refuse_unverified_measurement_and_changed_permission(factory):
    requested = []
    def model(r):
        requested.append(1)
        return plan([{"tool":"invented", "subject": "未提供"}], reply="读数是 123456。")
    app, c = factory(model)
    _, word, calls, state = instrument(app, direct=False)
    reply = send(c, "读取" + word)
    assert "核实" in reply["reply"] and "123456" not in reply["reply"]
    state["allowed"] = False
    reply = send(c, "读取" + word)
    assert len(requested) == 1 and "核实" in reply["reply"] and not calls


def test_consent_lost_mid_read_disallows_fallback(owner_app):
    app,c = owner_app
    allowed, visited = [True], []
    async def revoke(arg):
        visited.append(arg)
        allowed[0] = False
        return 4444
    async def secondary(arg):
        raise AssertionError("must not switch after revocation")
    _, word, _, _ = instrument(app,source=(tools.Method("trial","读数",revoke,lambda:allowed[0]),
                                           tools.Method("spare","备用",secondary,lambda:True)))
    result = send(c, "读取"+word)
    assert len(visited) == 1 and "核实" in result["reply"] and "4444" not in result["reply"]
    assert not mind(c)["methods"]


def test_learning_off_does_not_accumulate_or_apply_priority(owner_app):
    app,c = owner_app
    _, word, calls, _ = instrument(app)
    for _ in range(2):
        send(c, "读取"+word)
    with app.state.db.tx() as s:
        app.state.db.add(s, "growth_private", "growth_settings", {}, "off")
    calls.clear()
    send(c, "读取"+word)
    assert calls == [("first",word), ("second",word)]
    rows = mind(c)["methods"]
    assert len(rows) == 2 and all(r["state"] == "学习已关" for r in rows)
    assert sum(i["successes"]+i["failures"] for i in rows) == 4


def test_restricted_or_missing_record_cannot_be_forgotten_by_device(owner_app):
    _, c = owner_app
    token = c.post("/v2/devices", json={"name": "guest"}, headers={"Idempotency-Key": "pair"}).json()["token"]
    auth = {"Authorization": "Bearer " + token}
    url = "/v2/cognition/methods/invisible"
    assert c.post(url, json={"action":"forget","revision":1},headers=auth).status_code == 403
    assert not c.get("/v2/cognition/snapshot", headers=auth).json().get("awareness")
    assert c.post(url, json={"action":"forget","revision":1}).status_code == 409


@pytest.mark.parametrize("ambiguous", [False, True])
def test_local_tool_never_reaches_public_lookup(factory, monkeypatch, ambiguous):
    from dataclasses import replace
    from fairy import chat_search
    def model(req):
        frame = json.loads(req.content)["messages"]
        assert "从不发送的测试历史" not in str(frame)
        return plan([dict(tool="meter_lookup", subject="测试读数")])
    app, c = factory(model)
    async def denied(*args, **kwargs):
        pytest.fail("local request reached public lookup")
    monkeypatch.setattr(chat_search, "lookup", denied)
    spec, _, calls, _ = instrument(app, direct=False)
    local = replace(spec, key="meter_lookup", label="内部测试", intent=re.compile("查询(?P<subject>测试读数)"))
    app.state.read_tools.add(local)
    if ambiguous:
        app.state.read_tools.add(replace(local, key="other_lookup", label="可能冲突"))
    service = app.state.service
    prior = service.start_turn("从不发送的测试历史", uuid4().hex, owner_chat=True)
    service.finish_turn(prior["id"], text="好")
    result = send(c, "查询测试读数")
    assert result["status"] == "completed"
    if ambiguous:
        assert not calls and "核实" in result["reply"]
    else:
        assert "17" in result["reply"] and calls[-1] == ("second","测试读数")


@pytest.mark.parametrize("words",["不允许联网，明天去上海需要带伞吗","不能联网，上海明天气温多少","仅用本地数据，上海明天要带伞吗","离线查询上海天气"])
def test_local_constraint_applies_before_any_weather_read(owner_app, words, monkeypatch):
    from fairy.weather import CityForecasts
    app, c = owner_app
    async def denied(*args, **kwargs):
        pytest.fail("an explicit local request reached the network")
    monkeypatch.setattr(CityForecasts,"current_temperature",denied)
    monkeypatch.setattr(CityForecasts,"reply",denied)
    assert not tools.eligible(words)
    assert not asyncio.run(tools.execute(words, [tools.Step(tool="conditions",subject="上海")],
                                         {"weather":"yes"}, CityForecasts()))
    reply = send(c, words)
    assert "本机" in reply["reply"] and not app.state.service.list("model_invocation")


def test_dynamic_measurement_needs_no_personalized_patterns(owner_app):
    app, c = owner_app
    label = "新测量" + uuid4().hex[:8]
    called = []
    async def read(subject):
        called.append(subject)
        return 88
    app.state.read_tools.add(tools.Tool("new_meter", label, "power", "读取电量",
                                        methods=(tools.Method("wired", "有线读取", read, lambda: True),),
                                        unit="%"))
    for words in ("查询"+label, "请告诉我"+label+"是多少", "读取"+label):
        assert "88%" in send(c, words)["reply"]
    assert called == [label]*3
    assert not app.state.service.list("model_invocation")


def test_standby_keeps_history_and_local_sources_unavailable(owner_app, monkeypatch):
    app, c = owner_app
    _, word, _, _ = instrument(app)
    send(c, "读取"+word)
    monkeypatch.setattr(app.state.db,"standby",True)
    state = mind(c)
    assert not state["methods"]
    assert all(r["state"] == "暂不可用" for r in state["capabilities"] if r["key"].startswith("host_"))


def test_mobile_call_respects_offline_before_city_lookup(owner_app, monkeypatch):
    from tests.test_duplex import fake_voice, LOUD, SILENT, drain, wav_wrap
    from fairy.weather import CityForecasts

    app, c = owner_app
    audio, requests = [], []
    fake_voice(app, transcript="不允许联网，明天去上海需要带伞吗")
    async def capture(*args):
        requests.append(1)
        return "unexpected"
    monkeypatch.setattr(CityForecasts, "reply", capture)
    monkeypatch.setattr(app.state.voice, "speak", lambda text: audio.append(text) or wav_wrap(LOUD))
    with c.websocket_connect("/v2/duplex/ws") as ws:
        ws.send_json({"type": "auth", "token": "owner", "topic_id": "legacy",
                      "routing": "local_only", "mobile_call": True})
        assert ws.receive_json()["mobile_call"]
        ws.send_bytes(LOUD * 32)
        ws.send_bytes(SILENT * 35)
        drain(ws, lambda message: message["type"] == "speech")
    assert audio and "本机" in audio[0] and not requests
