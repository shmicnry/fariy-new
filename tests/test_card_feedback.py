"""Text responses apply to one unambiguous, visible delivery in the current topic."""

from datetime import datetime, timedelta, timezone

import pytest

from fairy import worker
from tests.test_card_lifecycle import card, receipt
from tests.test_chat_todos import respond, send
from tests.test_reminder_delivery import expire


def due(app, client, *requests):
    for words in requests:
        expire(app, send(client, words)["reminder"])
    assert len(worker.dispatch_due_reminders(app.state.db)) == len(requests)


@pytest.mark.parametrize("request_text,answer,execution", [
    ("待办，明天下午三点交报告", "我已经做完了。", "todo_completed"),
    ("明早七点叫我起床", "我起床了", "reminder_completed"),
    ("明天下午三点提醒我去拿快递", "收到了", "reminder_completed"),
    ("纪念日，明天入住新家", "知道了", "anniversary_acknowledged"),
])
def test_response_is_atomic_and_replayed(owner_app, request_text, answer, execution):
    app, client = owner_app
    due(app, client, request_text)
    original = card(client)
    result = send(client, answer, "said")
    assert result["card_response"]["card_id"] == original["id"]
    assert result["card_response"]["due_turn_id"] == original["due_turn_id"]
    assert receipt(client, result) == execution
    assert send(client, answer, "said")["id"] == result["id"]
    assert card(client)["status"] == "completed" and card(client)["revision"] == 2
    assert not result.get("reminder") and not app.state.service.list("model_invocation")


def test_snooze_text_reuses_one_card(owner_app):
    app, client = owner_app
    due(app, client, "明天下午三点提醒我交材料")
    before = datetime.now(timezone.utc)
    followup = send(client, "十分钟后再提醒我")
    assert receipt(client, followup) == "reminder_rescheduled"
    assert datetime.fromisoformat(card(client)["remind_at"]) >= before + timedelta(minutes=10)
    assert not card(client).get("due_turn_id")
    assert not worker.dispatch_due_reminders(app.state.db)


def test_simultaneous_alerts_no_guess(owner_app):
    app, client = owner_app
    due(app, client, "待办，明天下午三点交报告", "待办，明天下午三点取快递")
    reply = send(client, "做完了")
    assert "卡片" in reply["reply"] and not reply.get("card_response")
    assert all(item["status"] == "active" for item in client.get("/v2/cards").json())


@pytest.mark.parametrize("case", ["received", "hidden", "changed", "older", "other-session", "question"])
def test_stale_unrelated_or_ambiguous_words_do_nothing(owner_app, case):
    app, client = owner_app
    due(app, client, "待办，明天下午三点交报告")
    item = card(client)
    answer, sid = "做完了", None
    if case == "received":
        answer = "知道了"  # Knowing about a task is not completing it.
    elif case == "hidden":
        client.delete(f"/v2/sessions/legacy/messages/{item['due_turn_id']}-assistant").raise_for_status()
    elif case == "changed":
        respond(client, item, "snooze", minutes=5).raise_for_status()
    elif case == "older":
        send(client, "便笺：新的话题")
    elif case == "other-session":
        sid = client.post("/v2/sessions", json={}).json()["session_id"]
    elif case == "question":
        answer = "做完了吗？"
    turn = send(client, answer, sid=sid)
    assert not turn.get("card_response")
    assert client.get("/v2/cards").json()[0]["status"] == "active"


def test_notification_cursor_does_not_regress_on_delayed_ack(owner_app):
    app, client = owner_app
    due(app, client, "明天下午三点提醒我交材料")
    high = client.get("/v2/notifications").json()["items"][0]["id"]
    for request in (high, 0):
        read = client.post("/v2/notifications/read", json={"through": request}).raise_for_status().json()
        assert read["through"] == high
    assert client.get("/v2/notifications").json()["unread"] == 0
