"""Keep the current question fixed and vary just one source of evidence."""
from datetime import UTC, datetime, timedelta
import json
import time

import pytest

from fairy import language_dialogue as speech, live_priority, read_tools
from fairy.store import Record
from tests.test_cognition_seeds import note
from tests.test_turn_cognition import chat
from tests.test_v18_cognition import send
from tests.test_v22_tools import instrument, mind


def test_every_offered_choice_is_selectable_and_expires():
    # A second decoding can add another name to two phonetically identical cities.
    r = speech.interpret(None, "福周天气", alternate="扬州天气")
    options = r.clarify.candidates
    assert len(options) == 3 and all(name in speech.clarification_prompt(r.clarify) for name in options)
    for phrase, name in zip(("第一个", "第二个", "第三个"), options, strict=True):
        picked = speech.interpret(None, phrase, (time.monotonic()+60, r.city[1]), r.clarify)
        assert picked.city == (name, r.city[1])
    for phrase in ("第3个", "第三", "3"):
        assert speech._confirmed(phrase, r.clarify) == options[-1]
    for phrase in ("第四个", "第零个", "不要第三个", "如果选第三个", "选第三个再发给他"):
        assert speech._confirmed(phrase, r.clarify) is None
    assert speech._confirmed("第三个", speech.Clarification("x", options, 0)) is None


def test_same_question_new_experience_override_and_revocation(chat):
    client, say, topic, prompts = chat
    service = client.app.state.service
    q = "一起讨论蓝桥排版的例子"
    preference = "我喜欢蓝桥排版先看例子"
    def ask(words=q):
        row = say(words, topic())
        state = mind(client)["judgment"]
        assert state and state["focus"] == row["focus"]
        assert "蓝桥" not in str(state) and "先看例子" not in str(state)
        return row, state
    note(service, "first", preference)
    assert not ask()[1]["seed_ids"]
    second, ref = note(service, "second", preference)
    r, state = ask()
    assert state["seed_ids"] and ref in r["source_ids"] and second in r["source_ids"]
    assert "independent_support" in json.dumps(prompts[-1])
    assert sum(e["kind"] == "quoted_memory" for e in r["cognition"]["workspace"]["selected"]) == 1
    assert not ask("这次不要例子，只讲蓝桥排版")[1]["seed_ids"]
    assert not ask("今天想聊聊山楂树")[1]["seed_ids"]
    service.invalidate(second, 1)
    assert not ask()[1]["seed_ids"]
    assert "independent_support" not in json.dumps(prompts[-1])


def test_copies_are_not_personal_experience(chat):
    client, say, topic, prompts = chat
    service = client.app.state.service
    words = "我喜欢蓝桥排版"
    for i in range(3):
        row = service.material(str(i), words, f"source{i}")["material"]
        service.memory(words, [row["id"]], f"remember{i}")
    say("蓝桥排版", topic())
    assert not mind(client)["judgment"]["seed_ids"]
    assert "independent_support" not in json.dumps(prompts[-1])


def test_pressure_limits_background_only_and_owner_controls_growth(chat, monkeypatch):
    c, say, topic, _ = chat
    for i in range(2):
        note(c.app.state.service, str(i), "我喜欢南湖画展")
    monkeypatch.setattr(live_priority, "host_pressure", lambda: True)
    assert say("南湖画展值得看吗", topic())["cognition"]["workspace"]["threshold"] > .55
    assert mind(c)["judgment"]["seed_ids"]
    with c.app.state.db.tx() as s:
        c.app.state.db.add(s, "growth_private", "growth_settings", {}, "off")
    assert not mind(c)["judgment"]["seed_ids"]
    say("南湖画展值得看吗", topic())
    assert not mind(c)["judgment"]["seed_ids"]


def test_predictions_recorded_before_outcome_and_invalidated(owner_app):
    app, c = owner_app
    spec, word, calls, state = instrument(app)
    first = send(c, "读取"+word)
    second = send(c, "读取"+word)
    assert all(row["trials"] == 0 for row in mind(c)["methods"])
    send(c, "读取"+word)
    assert mind(c)["judgment"]["basis"]
    state["second"] = None
    send(c, "读取"+word)
    method = next(m for m in mind(c)["methods"] if m["method"].startswith("second"))
    assert method["trials"] == 2 and method["matches"] == 1
    with app.state.db.tx() as s:
        s.get(Record, first["id"]).revision += 1
    method = next(m for m in mind(c)["methods"] if m["method"].startswith("second"))
    # The fourth prediction used turns 2 and 3. Only the third relied on turn 1.
    assert (method["trials"], method["matches"]) == (1, 0)
    with app.state.db.tx() as s:
        s.get(Record, second["id"]).revision += 1
    method = next(m for m in mind(c)["methods"] if m["method"].startswith("second"))
    assert method["trials"] == 0


@pytest.mark.parametrize("mismatch", ["metric", "unit", "stale", "future", "value", "range"])
def test_invalid_observation_falls_back_without_claiming_it_as_success(owner_app, mismatch):
    app, c = owner_app
    def reading(target, value):
        now = datetime.now(UTC)
        data = dict(value=value, metric=target, unit="%", observed_at=now)
        if value == 73:
            data.update({"unit":{"unit":"K"}, "metric":{"metric":"other"},
                         "future":{"observed_at":now+timedelta(days=1)},
                         "stale":{"observed_at":now-timedelta(hours=1)},
                         "range":{"value":125}, "value":{"value":float("nan")}}[mismatch])
        return read_tools.Observation(**data)
    async def first(arg):
        return reading(arg, 73)
    async def fallback(arg):
        return reading(arg, 55)
    methods = (read_tools.Method("one","甲",first,lambda:True), read_tools.Method("two","乙",fallback,lambda:True))
    app.state.read_tools.add(read_tools.Tool("meter","测量甲","test","测试",methods,unit="%",bounds=(0,100),max_age=20))
    answer = send(c, "查询测量甲")
    assert "55%" in answer["reply"] and "73" not in answer["reply"]
    assert sorted((x["successes"],x["failures"]) for x in mind(c)["methods"]) == [(0,1),(1,0)]
    assert "切换" in str(mind(c)["judgment"]["basis"])


def test_method_upgrade_does_not_inherit_old_trust(owner_app):
    from dataclasses import replace
    app,c = owner_app
    spec, word, calls, _ = instrument(app)
    for _ in range(2):
        send(c, "读取"+word)
    upgraded = replace(spec, methods=tuple(replace(m, version="2") for m in spec.methods))
    reg = app.state.read_tools
    reg.tools.clear()
    reg.add(upgraded)
    calls.clear()
    assert not mind(c)["methods"]
    send(c, "读取"+word)
    assert calls[0][0] == "first"


def test_challenge_rechecks_only_live_local_evidence_and_keeps_disagreement(owner_app):
    app, c = owner_app
    spec, word, calls, state = instrument(app)
    state["first"] = 19
    first = send(c, "读取"+word)
    assert len(calls) == 1 and "19" in first["reply"]
    answer = send(c, "再核实一下")
    assert [r[0] for r in calls] == ["first", "first", "second"]
    assert "不一致" in answer["reply"] and first["id"] in answer["source_ids"]
    assert mind(c)["judgment"]["uncertainty"]
    # Conflicting values do not train a preferred method.
    assert sum(m["successes"] for m in mind(c)["methods"]) == 1
    state["first"] = state["second"]
    send(c, "读取"+word)
    checked = send(c, "你确定吗")
    assert "17" in checked["reply"] and "重新" in mind(c)["judgment"]["approach"]
    assert "一致" in str(mind(c)["judgment"]["basis"])
    calls.clear()
    topic = c.post("/v2/sessions", json={}).json()["session_id"]
    send(c, "再核实一下", sid=topic)
    assert not calls
    send(c, "读取"+word)
    state["allowed"] = False
    calls.clear()
    send(c, "再核实一下")
    assert calls == []


def test_repeated_setbacks_change_choices_but_single_day_does_not(owner_app):
    from tests.test_home_life import setup, receipt, NOON, home_life
    app, c = owner_app
    db = app.state.db
    setup(c, activities=["read", "game"], interests={"game":4, "read":3}, autonomous=True, local_choice=False)
    def options(now=NOON):
        with db.sessions() as s:
            return [r.activity for _, r, _ in app.state.home._options(s, home_life.preferences(s)[0], now, False)]
    for _ in range(5):
        receipt(db, NOON, status="blocked")
    assert "game" in options()
    old = receipt(db, NOON - timedelta(days=1), status="blocked")
    assert options() == ["read"]
    assert "game" in options(NOON + timedelta(days=7))
    with db.tx() as s:
        s.get(Record, old).status = "revoked"
    assert "game" in options()
    receipt(db, NOON - timedelta(days=1), status="blocked")
    receipt(db, NOON, status="completed")
    assert "game" in options()


def test_independent_evidence_triggers_reasoning_without_challenge(chat):
    from fairy.knowledge import KnowledgeService
    c, say, topic, prompts = chat
    knowledge = KnowledgeService(c.app.state.db)
    text = "云桥灯是白色"
    material = knowledge.material("测试",text,"one")["material"]
    knowledge.claim("云桥灯","颜色","白色",material["id"],text,"two",basis="prediction")
    row = say("云桥灯的颜色",topic())
    assert row["model_route"]["review_level"] == "recheck"
    assert "prediction" in json.dumps(prompts[-1])
    assert "预测" in mind(c)["judgment"]["uncertainty"]
    assert "实证" in row["reply"]
    assert not c.get("/v2/cards").json()



def test_picking_by_number_is_not_a_permanent_correction(owner_app):
    app, client = owner_app
    r = speech.interpret(app.state.db, "福周天气", alternate="扬州天气")
    result = speech.interpret(app.state.db, "第三个", (time.monotonic()+60, r.city[1]), r.clarify)
    assert result.city == (r.clarify.candidates[-1], r.city[1])
    assert not client.get("/v2/cognition/language").json()["corrections"]


def test_imported_first_person_words_cannot_steer_personal_preferences(chat):
    c, say, topic, prompts = chat
    service = c.app.state.service
    words = "我喜欢蓝桥排版"
    for i in range(2):
        ref = service.material(str(i), f"阅读材料{i}，{words}", f"book{i}")["material"]
        service.memory(words, [ref["id"]], f"memo{i}")
    say("蓝桥排版", topic())
    assert not mind(c)["judgment"]["seed_ids"]
    assert "independent_support" not in json.dumps(prompts[-1])


@pytest.mark.parametrize("days", [1, 7, 30])
def test_method_order_retains_then_expires(owner_app, monkeypatch, days):
    from fairy import method_memory
    app, c = owner_app
    _, word, calls, _ = instrument(app)
    for _ in range(2):
        send(c, "读取" + word)
    today = datetime.now(UTC)
    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return today + timedelta(days=days)
    monkeypatch.setattr(method_memory, "datetime", Clock)
    calls.clear()
    send(c, "读取" + word)
    assert calls[0][0] == ("second" if days < 30 else "first")


def test_rolling_history_removes_dependencies_beyond_the_window(owner_app):
    from fairy import method_memory
    app, c = owner_app
    _, word, calls, state = instrument(app)
    state["first"] = 53
    for _ in range(14):
        send(c, "读取" + word)
    with app.state.db.sessions() as s:
        events = json.loads(s.scalar(method_memory._rows()).payload)["events"]
    assert len(events) == 12
    assert all(not pred or set(pred[1]) <= {e[0] for e in events} for _, _, _, pred in events)
    method, = mind(c)["methods"]
    assert method["trials"] == method["matches"] == 10


def test_manual_excerpt_retains_its_source_not_an_owner_preference(chat):
    c, say, topic, prompts = chat
    service = c.app.state.service
    quote = "我喜欢喝南湖白茶"
    text = "亲友转述，" + quote
    for i in range(2):
        material = service.material(str(i), text, f"origin{i}")["material"]
        service.memory(quote, [material["id"]], f"manual{i}")
    context, _ = service.model_context("我喜欢喝什么？")
    assert not context["entries"]
    say("南湖白茶", topic())
    assert "independent_support" not in json.dumps(prompts[-1])


def test_synthetic_feedback_cannot_become_a_personal_experience(owner_app):
    from tests.test_practice import feedback, play
    from fairy.seeds import project_seeds
    from fairy.store import view
    app, c = owner_app
    service = app.state.service
    for _ in range(2):
        assert feedback(c, play(c), "encouraging").status_code == 200
    with service.db.sessions() as session:
        notes = [view(r) for r in service.rows(session, "memory")]
        assert len(notes) == 2
        assert not project_seeds(session, service, notes, [], personal=True)


def test_mixed_evidence_keeps_qualifier_and_prioritizes_observations(chat):
    from fairy.knowledge import KnowledgeService
    c, say, topic, prompts = chat
    knowledge = KnowledgeService(c.app.state.db)
    for value, basis in (("白色", "prediction"), ("红色", "observation")):
        line = "云桥灯是" + value
        source = knowledge.material(basis, line, basis)["material"]
        knowledge.claim("云桥灯", "颜色", value, source["id"], line, basis + "-claim", basis=basis)
    result = say("云桥灯的颜色", topic())
    assert "实证" in result["reply"] and "预测" in result["reply"]
    assert "observation" in json.dumps(prompts[-1])
