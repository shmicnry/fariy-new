"""Novel labels, values and methods are bound only in test setup."""
import asyncio
import json
from uuid import uuid4

import pytest

from fairy import read_tools, web_search
from fairy.store import Record
from tests.test_v18_cognition import send
from tests.test_v22_tools import mind
from tests.test_dialogue_continuity import chat


def pair(app, *, different=False):
    calls = []
    values = {"a": 42, "b": 10, "allowed": True, "primary": False}
    async def first(metric):
        calls.append(("one", metric))
        return values[metric] if values["primary"] else None

    async def other(metric):
        calls.append(("two", metric))
        return values[metric]

    methods = (read_tools.Method("sensor", "读数甲", first, lambda: values["allowed"]),
               read_tools.Method("alternate", "读数乙", other, lambda: values["allowed"]))
    labels = ["项目" + uuid4().hex[:6] for _ in range(2)]
    for i, metric in enumerate(("a", "b")):
        app.state.read_tools.add(read_tools.Tool(
            "random_" + uuid4().hex[:8], labels[i], "new_family", "未知仪器", methods, metric=metric,
            bounds=(0, 100), unit="kg" if different and i else "m"))
    return "读取" + "和".join(labels), calls, values


def test_composed_read_then_fresh_follow_up_and_learning(owner_app):
    app, c = owner_app
    words, calls, v = pair(app)
    r = send(c, words + "，相差多少")
    assert "32m" in (r["reply"] or "") and len(calls) == 4
    trace = mind(c)["decisions"][0]
    assert trace["state"] == "verified" and trace["kind"] == "compare" and trace["fallback"]
    assert "项目" not in str(trace) and "42" not in str(trace)
    assert sum(m["successes"] for m in mind(c)["methods"]) == 1
    v["a"] = 35
    second = send(c, "那合计呢")
    assert "45m" in (second["reply"] or "") and r["id"] in second["source_ids"]
    calls.clear()
    third = send(c, words)
    assert calls == [("two","a"), ("two","b")]
    assert mind(c)["decisions"][0]["learned"]
    with app.state.db.tx() as s:
        row = s.get(Record, third["id"])
        row.payload = json.dumps({**json.loads(row.payload), "hidden_roles": ["assistant"]})
    before = list(calls)
    send(c, "那相差多少呢")
    assert before == calls


def test_actual_host_composition(owner_app, monkeypatch):
    from fairy import host_readings
    app, c = owner_app
    monkeypatch.setattr(host_readings, "primary", lambda path, metric: {"free": 40, "total": 160}[metric])
    result = send(c, "查一下本机磁盘可用空间和磁盘总容量，前者占后者的百分比")
    assert "25%" in (result["reply"] or "")
    assert not app.state.service.list("model_invocation")


def test_missing_cannot_satisfy_comparison(owner_app):
    app, c = owner_app
    words, calls, v = pair(app)
    v["b"] = None
    result = send(c, words + "，相差多少")
    assert "42m" in (result["reply"] or "") and "未核实" in result["reply"]
    assert "相差 42" not in result["reply"]
    assert mind(c)["decisions"][0]["state"] == "partial"


def test_mixed_units_preflight_and_instruction_boundaries(owner_app):
    app, c = owner_app
    words, calls, _ = pair(app, different=True)
    result = send(c, words + "，相差多少")
    assert "单位" in (result["reply"] or "")
    for query in ("不要"+words, "转述"+words, words+"和不存在的项目", words+"并发送给他"):
        send(c, query)
    assert not calls


def test_review_conflict_no_training(owner_app):
    app, c = owner_app
    words, calls, v = pair(app)
    send(c, words)
    before = sum(m["successes"] for m in mind(c)["methods"])
    v["primary"] = True
    v["a"] = 70
    original = app.state.read_tools.tools
    tool = next(t for t in original.values() if t.family=="new_family")
    from dataclasses import replace
    async def inconsistent(metric):
        return 34
    methods = (tool.methods[0], replace(tool.methods[1], read=inconsistent))
    for key, t in list(original.items()):
        if t.family == tool.family:
            original[key] = replace(t, methods=methods)
    r = send(c, "再核实一下")
    assert "不一致" in (r["reply"] or "")
    assert mind(c)["decisions"][0]["state"] == "disputed"
    assert sum(m["successes"] for m in mind(c)["methods"]) == before


def test_search_chrome_empty_switches_to_equivalent_transport(monkeypatch):
    import httpx
    monkeypatch.setenv("FAIRY_SEARXNG_PORT", "8889")
    calls = []
    async def chrome(endpoint, query):
        calls.append(("browser",query))
        return {"results":[]}
    async def get(self, url, params):
        calls.append(("http",params["q"]))
        return httpx.Response(200, request=httpx.Request("GET",url),
                              json={"results":[{"url":"https://example.org/demo"}]})
    monkeypatch.setattr(web_search,"browser_query",chrome)
    monkeypatch.setattr(httpx.AsyncClient,"get",get)
    reply = asyncio.run(web_search.search("公开样本",browser=True))
    assert reply["results"] and not reply["browser"] and reply["fallback"]
    assert calls == [("browser","公开样本"), ("http","公开样本")]


def test_planner_solves_unordered_graph_once_and_rechecks():
    import fairy
    import importlib.util
    assert importlib.util.find_spec("fairy.decision")
    from fairy.decision import Plan, Method
    seen = []
    def step(name, value):
        async def read(inputs):
            seen.append(name)
            return value if not inputs else sum(inputs.values())
        return read
    methods = [
        Method("finish", "result", ("left", "right"), step("finish",0)),
        Method("a", "left", ("seed",), step("a",0)),
        Method("b", "right", ("seed",), step("b",0)),
        Method("bad", "seed", (), step("bad",None)),
        Method("good", "seed", (), step("good",9)),
    ]
    p = Plan(methods)
    assert asyncio.run(p.solve("result")) == 18
    assert seen == ["bad","good","a","b","finish"]
    assert p.fallback
    with pytest.raises(ValueError):
        Plan([Method("loop","goal",("goal",),step("loop",0))])
    with pytest.raises(ValueError):
        Plan([methods[0]])
    assert "loop" not in seen


def test_card_keeps_focus_but_not_the_old_value(owner_app):
    app, c = owner_app
    words, calls, v = pair(app)
    row = send(c, words)
    card = send(c, "整理成卡片")
    assert row["id"] in card["source_ids"] and card["dynamic_card"]
    assert mind(c)["decisions"][0]["kind"] == "format"
    v["b"] = 21
    result = send(c, "那相差多少呢")
    assert "21m" in (result["reply"] or "") and "10m" not in result["reply"]
    assert card["id"] in result["source_ids"]


def test_web_focus_after_format(chat, monkeypatch):
    send_text, prior, prompts, searches = chat
    from fairy import chat_search
    from datetime import date
    monkeypatch.setattr(chat_search, "search_today", lambda zone: date(2026, 12, 19))
    monkeypatch.setattr(web_search, "read_page", lambda url: "2026年12月21日 展览 门票 88元")
    first = send_text("搜展览门票多少钱，下周一的")
    assert first["model_route"]["decision"]["state"] == "verified"
    card = send_text("整理下，用卡片形式发我")
    assert card.get("dynamic_card") and "example.org" in card["reply"] and not prompts
    result = send_text("那下周二呢")
    assert len(searches) == 2 and "2026-12-22" in searches[-1]
    assert "88元" not in result["reply"] and result["model_route"]["decision"]["state"] == "partial"


def test_guard_revoked_while_waiting_for_dependency():
    from fairy.decision import Plan, Method, Invalidated
    active = [True]
    async def read(inputs):
        active[0] = False
        return 42
    async def never(inputs):
        pytest.fail("lost authorization must stop every remaining operation")
    p = Plan([Method("read","input",(),read), Method("other","input",(),never),
              Method("combine","output",("input",),never)], guard=lambda: active[0])
    with pytest.raises(Invalidated):
        asyncio.run(p.solve("output"))


def test_switched_topic_does_not_rebind_local(owner_app):
    app, c = owner_app
    words, calls, v = pair(app)
    send(c, words)
    calls.clear()
    sid = c.post("/v2/sessions", json={}).json()["session_id"]
    send(c, "那合计呢", sid=sid)
    assert not calls


def test_ratio_cannot_invent_value_for_zero(owner_app):
    app, c = owner_app
    words, calls, v = pair(app)
    v["b"] = 0
    result = send(c, words + "，占比多少")
    assert "分母为零" in (result["reply"] or "") and "%" not in result["reply"]
    assert mind(c)["decisions"][0]["state"] == "partial"


def test_layout_failure_does_not_report_success(owner_app, monkeypatch):
    from fairy import dynamic_cards
    app, client = owner_app
    words, _, _ = pair(app)
    original = send(client, words)
    monkeypatch.setattr(dynamic_cards, "attach", lambda *args: None)
    result = send(client, "整理成卡片")
    assert result["reply"] == original["reply"]
    assert mind(client)["decisions"][0]["state"] == "partial"


def test_mixed_local_names_never_fall_through_to_public_search(owner_app):
    from fairy import decision_read
    app, _ = owner_app
    words, _, _ = pair(app)
    assert decision_read.bind(app.state.read_tools, "查询未知和" + words.split("和")[1]) == []


def test_equivalent_numeric_observations_agree():
    from fairy import decision
    assert not decision.conflict({"one": 19, "two": 19.0})


def test_undated_public_goal_survives_card_then_explicit_research(chat, monkeypatch):
    send_text, _, _, searches = chat
    from fairy import chat_search
    from datetime import date
    monkeypatch.setattr(chat_search, "search_today", lambda zone: date(2026, 12, 19))
    first = send_text("联网搜展览")
    assert "example.org" in first["reply"]
    send_text("整理成卡片")
    result = send_text("再搜一次")
    assert searches == ["展览", "展览"]
    assert result["model_route"]["decision"]["continued"]
    assert first["id"] in result["source_ids"]
    send_text("改成下周三")
    assert searches[-1] == "展览 2026-12-23"
    send_text("再搜一次", sid=send_text.other)
    assert len(searches) == 3


def test_when_snippets_fail_use_only_accessible_pages(monkeypatch):
    from fairy import chat_search
    history = []
    async def search(*args, **kwargs):
        return dict(results=[dict(url="https://" + name + ".example/item", title=name, snippet="无摘要")
                             for name in ("first", "second")], partial=False)
    monkeypatch.setenv("FAIRY_SEARXNG_PORT", "8081")
    monkeypatch.setattr(web_search, "search", search)
    monkeypatch.setattr(web_search, "read_page", lambda url: "验证码" if "first" in url else "样本颜色为蓝色")

    class Router:
        transport = None
        async def summarize_search(self, query, hits):
            history.append([h["snippet"] for h in hits])
            if history[-1] == ["样本颜色为蓝色"]:
                return "蓝色", [0]

    reply, route = asyncio.run(chat_search.search_reply("样本颜色", Router()))
    assert history == [["无摘要", "无摘要"], ["样本颜色为蓝色"]]
    assert "second.example" in reply and "first.example" not in reply and "蓝色" in reply
    assert route["decision"]["fallback"] and "read" in route["decision"]["steps"]


def test_nested_presentations_do_not_change_goal(owner_app):
    app, client = owner_app
    words, calls, values = pair(app)
    source = send(client, words)
    for _ in range(2):
        assert send(client, "整理成卡片").get("dynamic_card")
    calls.clear()
    values["a"] = 16
    result = send(client, "那合计呢")
    assert calls and "26m" in result["reply"] and source["id"] in result["source_ids"]


def test_receipt_not_reused_after_host_handoff(owner_app):
    from fairy import embodiment
    app, client = owner_app
    words, calls, _ = pair(app)
    send(client, words)
    assert mind(client)["decisions"]
    with app.state.db.tx() as session:
        record = embodiment.authority(session)
        payload = json.loads(record.payload)
        payload["epoch"] += 1
        record.payload = json.dumps(payload)
        record.revision += 1
    assert mind(client)["decisions"] == []
    calls.clear()
    send(client, "那合计呢")
    assert not calls
