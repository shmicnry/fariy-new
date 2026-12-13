"""A due reminder is an assistant-only delivery, never another conversation request."""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest

from fairy import worker
from fairy.store import Record
from tests.test_chat_todos import dispatch_at, history, respond, send


def timeline(client):
    return client.get("/v2/conversation/messages").raise_for_status().json()["messages"]


def expire(app, card, legacy=False):
    # Keep the database clock real so follow-up turns sort after the delivery.
    past = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
    with app.state.db.tx() as session:
        row = session.get(Record, card["card_id"])
        row.payload = json.dumps({**json.loads(row.payload), "remind_at": past})
        for turn in app.state.service.rows(session, "turn"):
            data = json.loads(turn.payload)
            receipt = data.get("reminder") or {}
            if receipt.get("card_id") == card["card_id"] and receipt.get("state") == "created":
                receipt["remind_at"] = past
                if legacy:
                    receipt.pop("card_revision", None)
                    receipt.pop("subtype", None)
                turn.payload = json.dumps(data)


@pytest.mark.parametrize("words,title", [
    ("明天七点叫我起床", "起床"),
    ("明天上午八点提醒我交材料", "交材料"),
    ("帮我记个待办，明天上午十点开会", "开会"),
])
def test_due_moves_receipt_to_one_assistant_only_turn_in_origin_topic(owner_app, monkeypatch, words, title):
    app, client = owner_app
    sid = client.post("/v2/sessions", json={}).json()["session_id"]
    original = send(client, words, sid=sid)
    card = original["reminder"]
    due = datetime.fromisoformat(card["remind_at"])
    assert dispatch_at(app, monkeypatch, due - timedelta(seconds=1)) == []
    assert len(timeline(client)) == 2 and timeline(client)[1]["card_reminder"]
    assert dispatch_at(app, monkeypatch, due) == [card["card_id"]]
    assert dispatch_at(app, monkeypatch, due + timedelta(hours=1)) == []
    user, confirmation, delivered = timeline(client)
    latest, = client.get("/v2/cards").json()
    assert user["role"] == "user" and confirmation["turn_id"] == original["id"]
    assert confirmation["card_reminder"] is confirmation["wake_reminder"] is None
    assert delivered["session_id"] == sid and delivered["role"] == "assistant"
    assert delivered["msg_id"] == latest["due_turn_id"] + "-assistant"
    assert delivered["reminder_state"] == "due" and title in delivered["content"]
    assert delivered["card_reminder"]["card_id"] == card["card_id"]
    assert delivered["card_reminder"]["card_revision"] == latest["revision"] == card["card_revision"]
    assert delivered["card_reminder"]["reminded_at"] == latest["reminded_at"]
    web = client.get("/v2/turns").json()[-1]
    assert web["model_route"]["provider"] == "reminder_due" and web["text"] == ""
    assert web["hidden_roles"] == ["user"] and web["reminder"]["state"] == "due"
    assert web["reminder"]["card_id"] == latest["id"] and web["id"] == latest["due_turn_id"]
    assert len(client.get("/v2/notifications").json()["items"]) == 1
    assert respond(client, latest, "cancel").json()["due_turn_id"] == latest["due_turn_id"]
    assert timeline(client)[-1]["card_reminder"]["state"] == "cancelled"


def test_legacy_card_concurrent_dispatch_does_not_disturb_clarification_or_memory(owner_app):
    app, client = owner_app
    service = app.state.service
    first = send(client, "明天早上七点提醒我喝水")["reminder"]
    expire(app, first, legacy=True)
    pending = send(client, "明天三点提醒我出门")
    assert pending["reminder"]["state"] == "pending"
    before = service.model_context("好")
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(worker.dispatch_due_reminders, [app.state.db] * 2))
    assert sorted(results) == [[], [first["card_id"]]]
    delivered, = [r for r in history(client) if r["reminder_state"] == "due"]
    assert delivered["card_reminder"]["card_id"] == first["card_id"]
    assert before == service.model_context("好")
    assert not any(service.list(kind) for kind in ("initiative_attempt", "initiative_delivery", "memory_proposal"))
    assert len(service.list("evidence")) == 2 and len(service.list("round")) == 2
    confirmed = send(client, "下午")["reminder"]
    assert confirmed["title"] == "出门" and "15:00" in confirmed["remind_at"]


def test_due_card_repeats_only_for_a_new_schedule_and_avoids_inflight_input(owner_app):
    app, client = owner_app
    service = app.state.service
    send(client, "明天上午七点提醒我交报告")
    moved = send(client, "改到上午八点")["reminder"]
    card, = client.get("/v2/cards").json()
    snoozed = respond(client, card, "snooze", minutes=10).json()
    expire(app, moved)
    draft = service.start_turn("我正在写一封信", "pending", owner_chat=True)
    assert worker.dispatch_due_reminders(app.state.db) == [snoozed["id"]]
    current = client.get("/v2/cards").json()[0]
    assert current.get("due_turn_id") and current["revision"] == snoozed["revision"]
    reply = service.finish_turn(draft["id"], text="好，慢慢写。")
    assert reply["reply"] == "好，慢慢写。"
    assert [r["turn_id"] for r in history(client) if r["card_reminder"]] == [current["due_turn_id"]]


@pytest.mark.parametrize("action", ["user", "assistant", "session", "evidence", "paired", "call", "suppressed"])
def test_invisible_source_never_reappears_as_a_chat_delivery(owner_app, action):
    app, client = owner_app
    turn = send(client, "明天上午七点提醒我交报告")
    card = turn["reminder"]
    expire(app, card)
    if action in ("user", "assistant"):
        client.delete(f"/v2/sessions/legacy/messages/{turn['id']}-{action}").raise_for_status()
    elif action == "session":
        client.delete("/v2/sessions/legacy").raise_for_status()
    elif action == "evidence":
        app.state.service.invalidate(turn["evidence_id"], 1)
    elif action == "suppressed":
        with app.state.db.tx() as s:
            app.state.service.bump_policy(s, [turn["evidence_id"]])
    else:
        with app.state.db.tx() as s:
            row = s.get(Record, turn["id"])
            change = {"owner_chat": False} if action == "paired" else {"call_only": True}
            row.payload = json.dumps({**json.loads(row.payload), **change})
    worker.dispatch_due_reminders(app.state.db)
    assert not any(m["reminder_state"] == "due" for m in timeline(client))
    assert not client.get("/v2/cards").json()[0].get("due_turn_id")


def test_non_chat_card_has_only_its_normal_notification(owner_app):
    app, client = owner_app
    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    app.state.service.custom_card("提交", "报告", "reminder", past, "direct")
    assert worker.dispatch_due_reminders(app.state.db)
    assert not timeline(client) and len(client.get("/v2/notifications").json()["items"]) == 1


def test_hiding_original_after_delivery_retires_only_its_derived_turn(owner_app):
    app, client = owner_app
    original = send(client, "明天上午七点提醒我报销")
    expire(app, original["reminder"])
    worker.dispatch_due_reminders(app.state.db)
    assert history(client)[-1]["reminder_state"] == "due"
    client.delete(f"/v2/sessions/legacy/messages/{original['id']}-user").raise_for_status()
    assert not any(row["reminder_state"] == "due" for row in history(client))
    assert not worker.dispatch_due_reminders(app.state.db)


def test_hidden_task_cannot_reappear_from_multiple_time_clarifications(owner_app):
    app, client = owner_app
    draft = send(client, "提醒我交报告")
    assert send(client, "明天")["reminder"]["state"] == "pending"
    confirmed = send(client, "下午三点")["reminder"]
    expire(app, confirmed)
    client.delete(f"/v2/sessions/legacy/messages/{draft['id']}-user").raise_for_status()
    assert worker.dispatch_due_reminders(app.state.db) == [confirmed["card_id"]]
    assert not any(row["reminder_state"] == "due" for row in history(client))


def test_rescheduled_receipt_cannot_replace_a_withdrawn_original(owner_app, monkeypatch):
    app, client = owner_app
    source = send(client, "明天上午七点提醒我交报告")
    moved = send(client, "改到上午八点")["reminder"]
    client.delete(f"/v2/sessions/legacy/messages/{source['id']}-assistant").raise_for_status()
    assert dispatch_at(app, monkeypatch, datetime.fromisoformat(moved["remind_at"])) == [moved["card_id"]]
    assert not any(row["reminder_state"] == "due" for row in history(client))


def test_snooze_status_belongs_only_to_its_latest_delivery(owner_app, monkeypatch):
    app, client = owner_app
    created = send(client, "明天七点喊我起床")
    assert "07:00" in created["reply"] and "请确认" not in created["reply"]
    expire(app, created["reminder"])
    worker.dispatch_due_reminders(app.state.db)
    first, = client.get("/v2/cards").json()
    updated = respond(client, first, "snooze", minutes=10).raise_for_status().json()
    assert updated["snoozed_turn_id"] == first["due_turn_id"] and not updated.get("due_turn_id")
    assert not timeline(client)[-1]["card_reminder"]
    assert dispatch_at(app, monkeypatch, datetime.fromisoformat(updated["remind_at"])) == [first["id"]]
    latest, = client.get("/v2/cards").json()
    assert not latest.get("snoozed_turn_id") and latest["due_turn_id"] != first["due_turn_id"]
