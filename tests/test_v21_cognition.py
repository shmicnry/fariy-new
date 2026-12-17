"""Owner-facing evidence, with an isolated database and no desktop dispatch."""
import json
from uuid import uuid4

import pytest

from fairy.store import Record
from tests.test_card_voice_choice import send
from tests.test_desktop_chat import desktop, tasks
from tests.test_p1 import factory
from tests.test_v18_brief import DAILY, ask, diary, ready
from tests.test_v18_cognition import send as chat


def overview(c):
    response = c.get("/v2/cognition/snapshot").raise_for_status()
    assert "no-store" in response.headers["cache-control"]
    return response.json()["awareness"]["overview"]


def test_facts_generate_unregistered_requests():
    from fairy.expression import Gap
    subject = uuid4().hex[:8]
    for n in range(1, 5):
        fields = tuple(uuid4().hex[:6] for _ in range(n))
        issue = Gap("missing", subject, fields)
        line = issue.say()
        assert subject in line and all(line.count(name) == 1 for name in fields)
        assert "没收到" in line and "已" not in line
    with pytest.raises(ValueError):
        Gap("completed", subject).say()


def test_no_model_or_example_for_missing_evidence(owner_app):
    app, c = owner_app
    for words, channel, expected in [
        ("获取我的精确位置", False, ("没收到", "位置", "iPhone")),
        ("设置一个提醒", False, ("还没建卡", "日期", "时间")),
        ("小鹿明天七点喊我起床", True, ("还没建卡", "明天", "叫醒")),
    ]:
        turn = send(c, words, audio=channel)
        assert all(part in turn["reply"] for part in expected), turn["reply"]
        assert not any(s in turn["reply"] for s in ("比如", "例如", "开会", "七点"))
        assert turn["model_route"]["gap"]["state"] in ("missing", "uncreated")
        assert not turn.get("reminder", {}).get("card_id")
    assert not c.get("/v2/cards").json() and not app.state.service.list("model_invocation")


def test_resume_cannot_guess_a_brief(owner_app):
    _, c = owner_app
    result = chat(c, "继续上次的任务")
    assert "简报" not in result["reply"] and "任务" in result["reply"]
    assert not result.get("model_route", {}).get("brief_request")


def test_mac_scope_and_approval_stay_intact(desktop):
    app, c = desktop
    original = chat(c, "在 Mac 上打开计算器")
    before = tasks(c)
    assert before[0]["status"] == "awaiting_approval"
    assert any(item["kind"] == "goal" and "Mac" in item["title"] for item in overview(c))
    for words in ("继续上次的任务", "接着昨天的事", "继续上次的 Mac 任务"):
        reply = chat(c, words)
        assert "Mac" in reply["reply"] and "确认" in reply["reply"] and "简报" not in reply["reply"]
        assert "Calculator" not in reply["reply"] and "已打开" not in reply["reply"]
    sid = c.post("/v2/sessions", json={}).json()["session_id"]
    assert "Mac" not in chat(c, "继续上次的任务", sid=sid)["reply"]
    assert tasks(c) == before
    with app.state.service.db.tx() as s:
        row = s.get(Record, original["id"])
        row.payload = json.dumps({**json.loads(row.payload), "hidden_roles": ["user"]})
    assert not any("Mac" in item["title"] for item in overview(c))
    assert "Mac" not in chat(c, "继续上次的任务")["reply"]


def test_live_brief_goal_uses_only_safe_fields(diary):
    _, c, _ = diary
    ready(diary)
    ask(c, DAILY)
    (item,) = [i for i in overview(c) if i["kind"] == "goal"]
    assert "简报" in item["title"] and "09:00" in item["detail"]
    assert "source_ids" not in item and "latitude" not in str(item)
    assert "09:00" in ask(c, "接着昨天的事")["reply"]



def test_split_capability_denial_is_checked_against_live_evidence():
    from fairy import action_check
    words = "能否设置提醒"
    assert action_check.classify(words, "设置提醒？这个我做不到。") == ("denial", "reminders")
    assert action_check.classify(words, "我支持设置提醒。不过，这个功能我没有。") == ("denial", "reminders")
    assert not action_check.classify(words, "可以设置提醒。每次都能在锁屏显示？这个我做不到。")
    assert not action_check.classify("翻译这句话", "设置提醒？这个我做不到。")


def test_disputed_answer_leaves_a_safe_review_then_disappears(factory):
    from tests.test_p1 import local
    app, c = factory(lambda req: local("我没有设置提醒的能力。"))
    reply = chat(c, "帮我再想想还有哪些办法")
    review = next(item for item in overview(c) if item["kind"] == "review")
    assert "提醒" in review["title"] and "提醒" in reply["reply"]
    assert "我没有" not in str(review)
    with app.state.service.db.tx() as s:
        row = s.get(Record, reply["id"])
        row.payload = json.dumps({**json.loads(row.payload), "hidden_roles":["user"]})
    assert not overview(c)


def test_completed_approval_is_not_actionable(owner_app):
    _, c = owner_app
    chat(c, "等我确认后再保存笔记：带上纸质资料")
    assert any(i["title"] == "事项确认" for i in overview(c))
    item, = c.get("/v2/approvals").json()
    c.post(f"/v2/approvals/{item['id']}/choices", headers={"Idempotency-Key": uuid4().hex},
           json=dict(choice="reject", action_digest=item["digest"], revision=item["revision"])).raise_for_status()
    assert not overview(c)
    assert "待确认" not in chat(c, "继续上次的任务")["reply"]
    assert not c.get("/v2/notes").json()


def test_resume_reminder_rechecks_source_and_never_writes_on_continue(owner_app):
    _, c = owner_app
    chat(c, "3点的时候提醒我喝水")
    chat(c, "你能发语音吗")
    resumed = chat(c, "继续上次的提醒")
    assert "提醒" in resumed["reply"] and "例如" not in resumed["reply"]
    assert resumed["model_route"]["gap"]["fields"] == ["日期", "时段（上午或下午）"]
    assert not c.get("/v2/cards").json()
    result = chat(c, "明天下午")
    assert "15:00" in result["reply"] and len(c.get("/v2/cards").json()) == 1
    assert not overview(c)


def test_ambiguous_goals_cannot_apply_the_wrong_confirmation(desktop):
    _, c = desktop
    chat(c, "在 Mac 上打开计算器")
    chat(c, "3点的时候提醒我喝水")
    result = chat(c, "继续上次的任务")
    assert all(word in result["reply"] for word in ("多项", "Mac", "提醒"))
    assert not c.get("/v2/cards").json() and tasks(c)[0]["status"] == "awaiting_approval"
    assert "Mac" not in chat(c, "继续提醒")["reply"]


@pytest.mark.parametrize("change", ["hidden", "revised"])
def test_source_changes_invalidate_resumed_reminder(owner_app, change):
    app, c = owner_app
    source = chat(c, "3点的时候提醒我喝水")
    chat(c, "继续上次的提醒")
    with app.state.service.db.tx() as s:
        row = s.get(Record, source["id"])
        if change == "hidden":
            row.payload = json.dumps({**json.loads(row.payload), "hidden_roles": ["user"]})
        else:
            row.revision += 1
    chat(c, "明天下午")
    assert not c.get("/v2/cards").json()


def test_call_can_review_but_cannot_adopt_a_typed_draft(owner_app):
    from fairy import continuity
    app, c = owner_app
    service = app.state.service
    chat(c, "3点的时候提醒我喝水")
    turn = service.start_turn("继续提醒", uuid4().hex, owner_chat=True, media_type="audio", call_only=True)
    response = continuity.handle(service, turn, "继续提醒")
    assert "提醒" in response["reply"] and "喝水" not in response["reply"]
    assert "resume_reminder" not in response["model_route"]
    assert not c.get("/v2/cards").json()


def test_long_chat_cannot_bury_desktop_task(desktop):
    app, c = desktop
    chat(c, "在 Mac 上打开计算器")
    service = app.state.service
    for _ in range(41):
        t = service.start_turn("闲聊", uuid4().hex, owner_chat=True)
        service.finish_turn(t["id"], text="好的")
    assert "Mac" in chat(c, "继续上次的任务")["reply"]
    assert tasks(c)[0]["status"] == "awaiting_approval"


def test_numbered_resume_uses_only_the_preceding_choices(desktop):
    _, c = desktop
    first = chat(c, "在 Mac 上打开计算器")
    second = chat(c, "3点的时候提醒我喝水")
    menu = chat(c, "继续上次的任务")
    assert "第1项" in menu["reply"] and "第2项" in menu["reply"]
    receipt = chat(c, "继续第二项")
    assert first["id"] in receipt["source_ids"] and second["id"] not in receipt["source_ids"]
    assert "Mac" in receipt["reply"] and "提醒" not in receipt["reply"]
    assert "Mac" not in chat(c, "继续第二项")["reply"]
    assert not c.get("/v2/cards").json() and tasks(c)[0]["status"] == "awaiting_approval"


def test_known_date_is_not_requested_again(owner_app):
    _, c = owner_app
    reply = chat(c, "明天3点提醒我喝水")["reply"]
    assert "上午" in reply and "下午" in reply
    assert all(word not in reply for word in ("例如", "哪一天", "日期"))
    assert "15:00" in chat(c, "下午")["reply"]
