"""V17 owner journeys through the real HTTP/model boundary, with fake providers."""
import json

import httpx
import pytest

from tests.test_outlook import diary
from tests.test_p1 import cloud, enable, factory, local, post


def test_every_owner_chat_knows_its_capabilities_without_sending_settings_to_cloud(factory):
    seen = []

    def model(req):
        seen.append(json.loads(req.content))
        return local("需要帮助", "needs_cloud", "knowledge_gap") if len(seen) == 1 else cloud("你好")

    _, client = factory(model)
    enable(client)
    response = post(client, "turns", {"text": "陪我聊会儿"}).json()
    assert response["reply"] == "你好"
    here, remote = [str(req["messages"]) for req in seen]
    assert all(x in here for x in ("ability_facts", "简报", "提醒", "回执"))
    assert "ability_facts" not in remote and "主动联系已" not in remote
    assert "Fairy" in remote and "能力" in remote


def test_capabilities_are_not_shared_with_paired_devices(factory):
    seen = []
    _, client = factory(lambda req: seen.append(json.loads(req.content)) or local())
    token = post(client, "devices", {"name": "paired"}, "pair").json()["token"]
    reply = client.post("/v2/turns", json={"text": "聊会儿天"},
                        headers={"Authorization": "Bearer " + token, "Idempotency-Key": "visitor"}).json()
    assert reply["reply"] == "本地回答"
    assert "ability_facts" not in str(seen) and "action_plan" not in str(seen)

def planned(steps, reply="我没有这种能力。"):
    answer = dict(reply=reply, outcome="answered", escalation_reason="none", action_plan=steps)
    return httpx.Response(200, json={"done": True, "message": {"content": json.dumps(answer)}})


def test_local_plan_proposes_only_verified_spans_then_executes_once(factory):
    calls = []
    steps = [dict(action="reminder", subject="取材料", when="明天上午九点")]
    app, client = factory(lambda req: calls.append(json.loads(req.content)) or planned(steps))
    first = post(client, "turns", {"text": "明天上午九点敲我一下，取材料"}, "request").json()
    assert "action_plan" in calls[0]["format"]["properties"]
    assert "09:00" in first["reply"] and "取材料" in first["reply"] and "确认" in first["reply"]
    assert first["reminder"]["state"] == "pending" and not client.get("/v2/cards").json()
    confirm = post(client, "turns", {"text": "确认"}, "ok").json()
    assert confirm["reminder"]["state"] == "created"
    assert post(client, "turns", {"text": "确认"}, "ok").json()["id"] == confirm["id"]
    item, = client.get("/v2/cards").json()
    assert "T09:00" in item["remind_at"] and item["title"] == "取材料"
    assert len(calls) == 1


def test_model_can_order_multiple_steps_and_never_partially_run_them(factory):
    steps = [dict(action="todo", subject="取文件", when="明天15:00"),
             dict(action="todo", subject="去盖章", when="明天16:00")]
    _, client = factory(lambda req: planned(steps))
    words = "明天15:00取文件，明天16:00去盖章，麻烦到时候叫一声"
    result = post(client, "turns", {"text": words}, "tasks").json()
    assert result["reminder"]["state"] == "pending" and not client.get("/v2/cards").json()
    assert "取文件" in result["reply"] and "去盖章" in result["reply"]
    saved = post(client, "turns", {"text": "确认"}, "ok").json()
    assert len(saved["reminder"]["items"]) == 2
    assert len(client.get("/v2/cards").json()) == 2


@pytest.mark.parametrize("step,text", [
    ({"action": "reminder", "subject": "取文件", "when": "明天10:00"}, "明天09:00取文件，给我个信号"),
    ({"action": "reminder", "subject": "去机场", "when": "明天09:00"}, "明天09:00取文件，给我个信号"),
    ({"action": "reminder", "subject": "取文件", "when": "明天09:00"}, "翻译「明天09:00取文件」"),
    ({"action": "reminder", "subject": "取文件", "when": "明天09:00"}, "明天09:00不用叫我取文件"),
    ({"action": "run", "subject": "取文件", "when": "明天09:00"}, "明天09:00取文件，给我个信号"),
])
def test_untrusted_plans_cannot_grant_authority(factory, step, text):
    _, client = factory(lambda req: planned([step], "收到"))
    result = post(client, "turns", {"text": text}, "r").json()
    assert not result.get("reminder") and not result["model_route"].get("daily_brief")
    post(client, "turns", {"text": "好的"}, "y")
    assert client.get("/v2/cards").json() == []

def test_no_swapped_or_truncated_times_in_plans(factory):
    steps = [dict(action="reminder", subject="领票", when="明天17:00"),
             dict(action="reminder", subject="入场", when="明天16:00")]
    _, c = factory(lambda req: planned(steps))
    result = post(c, "turns", {"text": "明天16:00领票，明天17:00入场，记得敲我一下"}).json()
    assert not result.get("reminder") and "还没" in result["reply"]
    assert not c.get("/v2/cards").json()


def test_suggested_note_reject_then_accept(factory):
    _, c = factory(lambda req: planned([dict(action="note", subject="停车位在三楼")]))
    text = "给我留个小条，停车位在三楼"
    assert "确认" in post(c, "turns", {"text": text}, "a").json()["reply"]
    post(c, "turns", {"text": "取消"}, "b")
    assert not c.get("/v2/cards").json()
    post(c, "turns", {"text": text}, "c")
    done = post(c, "turns", {"text": "确认"}, "d").json()
    assert done["reminder"]["state"] == "created"
    note, = c.get("/v2/cards").json()
    assert note["text"] == "停车位在三楼" and note["subtype"] == "note"


def test_everyday_plan_confirmation_rechecked_with_real_snapshot(factory, monkeypatch):
    from fairy import home, initiative
    from tests.test_home import setup
    from tests.test_outlook import switch
    monkeypatch.setattr(home, "machine_id", lambda: "fixture")
    app, c = factory(lambda req: planned([dict(action="daily_brief", subject="新闻", when="九点")]))
    setup(c, autonomous=True, auto_learn=True, activities=["read", "game"], daily_limit=4)
    switch(c)
    initiative.set_preferences(app.state.db, enabled=True)
    draft = post(c, "turns", {"text": "新闻天天九点送到我这里就好"}, "trial").json()
    assert "09:00" in draft["reply"] and "未设置" in draft["reply"]
    assert not draft["model_route"].get("daily_brief")
    sub = post(c, "turns", {"text": "确认"}, "yes").json()
    assert sub["model_route"].get("daily_brief") and draft["id"] in sub["source_ids"]
    assert "09:00" in post(c, "turns", {"text": "查看每日简报"}, "check").json()["reply"]


def test_denying_or_claiming_an_action_has_no_dependency_on_keyword_in_request(factory):
    from tests.test_growth import get
    replies = iter(("我没有定时推送的能力，也不能每天发消息。", "已经帮你订阅每日新闻简报了。",
                    "我不能帮你设置定时提醒。", "我已经帮你记到便笺里了。"))
    _, c = factory(lambda req: local(next(replies)))
    for i, expected in enumerate(("简报", "简报", "提醒", "便笺")):
        answer = post(c, "turns", {"text": "那件事你能处理吗"}, str(i)).json()
        assert expected in answer["reply"]
        assert answer["model_route"].get("action_check") in ("denial", "unsupported_claim")
        assert not answer["model_route"].get("daily_brief") and not answer.get("reminder")
    assert not c.get("/v2/cards").json()
    assert sum(t["occurrences"] for t in get(c)["tasks"]) == 4


def test_claim_is_never_streamed_before_a_receipt(factory):
    def model(req):
        answer = '{"reply":"我已经帮你设置好明天的提醒了。'
        pieces = [answer, '","outcome":"answered","escalation_reason":"none"}']
        return httpx.Response(200, text="\n".join(json.dumps(dict(done=i == 1, message={"content": s}))
                                                for i, s in enumerate(pieces)))
    _, c = factory(model)
    frames = [json.loads(line) for line in post(c, "turns/stream", {"text": "那件事呢", "routing": "local_only"}).iter_lines()]
    assert not any("preview" in frame for frame in frames)
    assert "还没" in frames[-1]["turn"]["reply"] and not c.get("/v2/cards").json()


def test_wrong_denial_from_cloud_does_not_override_local_capabilities(factory):
    _, c = factory(lambda req: local("转交", "needs_cloud", "capability_limit")
                   if req.url.host == "127.0.0.1" else cloud("我做不到，我没有设置提醒的能力。"))
    enable(c)
    turn = post(c, "turns", {"text": "你能替我处理一下吗"}).json()
    assert turn["model_route"]["cloud_used"] and "还没" in turn["reply"]
    assert "没有设置提醒的能力" not in turn["reply"]


def test_ordinary_speech_and_literal_tasks_are_not_action_claims(factory):
    _, c = factory(lambda req: local("翻译结果为「我已经设置提醒了」。"))
    result = post(c, "turns", {"text": "翻译这句话：I have set the reminder"}).json()
    assert result["reply"].startswith("翻译结果")
    assert not result["model_route"].get("action_check")

@pytest.mark.parametrize("words", ["明天09:00不需要提醒我开会", "明天09:00开会，别通知我", "明天09:00开会，别提醒我"])
def test_opt_out_never_suggested_by_planner(factory, words):
    _, c = factory(lambda req: planned([dict(action="reminder", subject="开会", when="明天09:00")]))
    first = post(c, "turns", {"text": words}, "request").json()
    assert not first.get("reminder")
    post(c, "turns", {"text": "好的"}, "ok")
    assert not c.get("/v2/cards").json()


def test_capability_suggestion_can_answer_a_question_without_writes(factory):
    _, c = factory(lambda req: planned([dict(action="capability", subject="reminders")]))
    result = post(c, "turns", {"text": "你能在我指定的时候帮忙叫一声吗？"}).json()
    assert result["model_route"]["provider"] == "capabilities"
    assert "提醒" in result["reply"] and not c.get("/v2/cards").json()


@pytest.mark.parametrize("reply,expected", [
    ("已添加提醒，需要调整时间吗？", "unsupported_claim"),
    ("我已帮你设置好提醒了，还需要别的吗？", "unsupported_claim"),
    ("已订阅「新闻简报」。", "unsupported_claim"),
    ("我会每天九点把新闻发给你。", "unsupported_claim"),
    ("我不能保证新闻简报准时送达。", None),
    ("这次我没有给你设置提醒。", None),
    ("我没有权限设置手机的锁屏提醒。", None),
    ("你可以说「已设置提醒」来举例。", None),
    ("你的提醒设置好了吗？", None),
    ("我没有收到相关的提醒记录。", None),
])
def test_action_output_distinguishes_questions_from_claims(reply, expected):
    from fairy import action_check
    outcome = action_check.classify("那件事呢", reply)
    assert (outcome[0] if outcome else None) == expected

def test_local_model_daily_paraphrase_still_requires_clock_evidence(factory):
    _, c = factory(lambda req: planned([dict(action="daily_brief", subject="新闻", when="每天九点")]))
    for i, hour in enumerate(["九点", "十九点"]):
        answer = post(c, "turns", {"text": f"新闻天天{hour}送到我这里就好"}, str(i)).json()
        assert bool(answer["model_route"].get("brief_draft")) == (i == 0)
        assert not answer["model_route"].get("daily_brief")

def test_read_news_then_review_daily_schedule_in_one_turn(factory, monkeypatch):
    from datetime import UTC, datetime
    from fairy import home, initiative, outlook, world_news
    from tests.test_home import setup
    from tests.test_outlook import article, switch
    monkeypatch.setattr(home, "machine_id", lambda: "fixture")
    steps = [dict(action="read_brief", subject="新闻"), dict(action="daily_brief", subject="新闻", when="九点")]
    app, c = factory(lambda req: planned(steps))
    setup(c, autonomous=True, auto_learn=True, activities=["read", "game"], daily_limit=4)
    switch(c)
    db = app.state.db
    initiative.set_preferences(db, enabled=True)
    now = datetime.now(UTC).replace(hour=4, minute=0)
    monkeypatch.setattr(outlook, "_now", lambda: now)
    data = article(now)
    monkeypatch.setattr(world_news, "collect", lambda *args: [data])
    monkeypatch.setattr(world_news, "fetch", lambda url: None)
    assert outlook.read_due(db, now)["status"] == "completed"
    draft = post(c, "turns", {"text": "先给我看看新闻，以后每天九点也来一份"}, "r").json()
    assert "未设置" in draft["reply"] and data["url"] in draft["reply"]
    assert draft["dynamic_card"]["family"] == "briefing" and "09:00" in str(draft["dynamic_card"])
    assert not draft["model_route"].get("daily_brief")
    assert post(c, "turns", {"text": "确认"}, "y").json()["model_route"]["daily_brief"]
    assert "09:00" in post(c, "turns", {"text": "查看每日简报"}, "status").json()["reply"]


def test_different_side_effects_cannot_be_silently_dropped_or_confirmed(factory):
    steps = [dict(action="note", subject="车在二楼"),
             dict(action="reminder", subject="取车", when="明天10:00")]
    _, c = factory(lambda req: planned(steps, "已经办好了。"))
    result = post(c, "turns", {"text": "车在二楼，留个条子，明天10:00敲我一下去取车"}, "r").json()
    assert "分开" in result["reply"] and not result.get("reminder")
    post(c, "turns", {"text": "确认"}, "y")
    assert not c.get("/v2/cards").json()

def test_natural_opt_out_does_not_elicit_a_proposal_or_a_growth_issue(factory):
    from tests.test_growth import get
    _, c = factory(lambda req: local("知道了，我不会提醒你。"))
    turn = post(c, "turns", {"text": "明天九点开会，但是别提醒我"}).json()
    assert "确认" not in turn["reply"] and "设置提醒" not in turn["reply"]
    assert not turn.get("reminder") and not get(c)["tasks"] and not c.get("/v2/cards").json()


def test_quoted_statement_does_not_trip_secondary_guard(factory):
    phrase = "翻译成中文：我没有设置提醒的能力。"
    _, c = factory(lambda req: local(phrase))
    result = post(c, "turns", {"text": "帮我翻译一下：我没有设置提醒的能力。"}).json()
    assert result["reply"] == phrase and not result.get("reminder")


def test_departure_followup_then_daily_news_does_not_confirm_old_proposal(diary, monkeypatch):
    from fairy import initiative
    from tests.test_briefings import load_news
    from tests.test_chat_todos import send

    db, client, clock = diary
    load_news(diary, monkeypatch, utc_hour=1)
    initiative.set_preferences(db, enabled=True)
    first = send(client, "明天八点半我要出发去科技园")
    reply = send(client, "你不应该帮我建个提醒吗")
    assert all(x in turn["reply"] for turn in (first, reply) for x in ("08:00", "08:30", "科技园", "还没"))
    assert not client.get("/v2/cards").json()
    news = send(client, "以后每天9点给我发新闻简报")
    assert news["model_route"]["daily_brief"] and "09:00" in news["reply"]
    assert not send(client, "好的").get("reminder")
    assert not client.get("/v2/cards").json()
    assert "09:00" in send(client, "查看每日简报")["reply"]
    assert initiative.publish_due(db, clock[0]) and not initiative.publish_due(db, clock[0])
    assert "已取消" in send(client, "取消每日简报")["reply"]
    assert "未设置" in send(client, "查看每日简报")["reply"]


@pytest.mark.parametrize("answer,flag", [
    ("已为你设好明早八点的出发提醒。", True),
    ("我已经设置好了，每天九点给你发新闻简报。", True),
    ("没问题，明天09:00准时提醒你出发。", True),
    ("没问题，明天09:00准时提醒你出发，还需要别的吗？", True),
    ("你可以设置闹钟，让手机明天09:00准时提醒你出发。", False),
    ("可以在明天09:00提醒你出发吗？", False),
    ("明天09:00提醒你出发，好吗？", False),
    ("这次还没设置，明天09:00提醒你出发可以吗？", False),
])
def test_audit_promises_across_clause_boundaries(answer, flag):
    from fairy import action_check
    issue = action_check.classify("这件事你办好了吗", answer)
    assert bool(issue and issue[0] == "unsupported_claim") == flag
