"""Owner-only cards are scheduled once and completed only by an explicit response."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from fairy import worker


def send(client, words, key=None, sid=None):
    response = client.post(
        "/v2/turns/stream", headers={"Idempotency-Key": key or str(uuid4())},
        json={"text": words, "session_id": sid, "routing": "local_only"},
    ).raise_for_status()
    return json.loads(response.text.splitlines()[-1])["turn"]


def history(client):
    return client.get("/v2/sessions/legacy/messages").raise_for_status().json()


def respond(client, card, action, key=None, **extra):
    return client.post(
        f"/v2/cards/{card['id']}/respond", headers={"Idempotency-Key": key or str(uuid4())},
        json={"revision": card["revision"], "action": action, **extra},
    )


def dispatch_at(app, monkeypatch, due):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return due.astimezone(tz)
    with monkeypatch.context() as patch:
        patch.setattr(worker, "datetime", Clock)
        return worker.dispatch_due_reminders(app.state.db)


def test_timed_todo_due_once_then_snooze_and_complete(owner_app, monkeypatch):
    app, client = owner_app
    words = "帮我添加一条待办，明天下午三点提醒我交报告"
    turn = send(client, words, "new")
    todo = turn.get("reminder") or {}
    assert todo.get("state") == "created" and todo["subtype"] == "todo"
    assert "15:00" in todo["remind_at"] and "15:00" in turn["reply"]
    assert send(client, words, "new")["id"] == turn["id"]
    execution = client.get(f"/v2/turns/{turn['id']}/receipt").json()["execution"]
    assert execution["status"] == "todo_created"
    card, = client.get("/v2/cards").json()
    assert card["title"] == "交报告" and card["id"] == todo["card_id"] and not card["action_authority"]
    assert history(client)[0]["card_reminder"] is None
    assert history(client)[1]["card_reminder"]["card_revision"] == card["revision"]
    due = datetime.fromisoformat(card["remind_at"])
    assert dispatch_at(app, monkeypatch, due - timedelta(seconds=1)) == []
    assert dispatch_at(app, monkeypatch, due) == [card["id"]]
    assert dispatch_at(app, monkeypatch, due) == []
    assert client.get("/v2/notifications").json()["items"][0]["body"] == "交报告"
    card, = client.get("/v2/cards").json()
    assert card["status"] == "active" and card["reminded_at"]
    assert history(client)[-1]["card_reminder"]["reminded_at"] == card["reminded_at"]
    now = datetime.now(timezone.utc)
    snoozed = respond(client, card, "snooze", "later", minutes=10).raise_for_status().json()
    assert datetime.fromisoformat(snoozed["remind_at"]) - now >= timedelta(minutes=10)
    assert snoozed["id"] == card["id"] and not snoozed.get("reminded_at")
    assert respond(client, card, "snooze", "later", minutes=10).json() == snoozed
    assert respond(client, card, "snooze", "later", minutes=11).status_code == 409
    assert respond(client, card, "complete").status_code == 409
    messages = history(client)
    assert not messages[-1]["card_reminder"] and messages[-1]["reminder_state"] == "due"
    assert not snoozed.get("due_turn_id")
    updated = messages[1]["card_reminder"]
    assert updated["state"] == "rescheduled" and updated["card_revision"] == snoozed["revision"]
    assert updated["remind_at"] == snoozed["remind_at"]
    assert dispatch_at(app, monkeypatch, datetime.fromisoformat(snoozed["remind_at"])) == [card["id"]]
    done = respond(client, snoozed, "complete", "done").raise_for_status().json()
    assert done["status"] == "completed" and done["completed_at"] and done["remind_at"] is None
    assert respond(client, snoozed, "complete", "done").json() == done
    assert respond(client, done, "snooze", minutes=10).status_code == 409
    assert dispatch_at(app, monkeypatch, due + timedelta(days=5)) == []
    latest, = [m for m in history(client) if m["card_reminder"]]
    assert latest["card_reminder"]["state"] == "completed" and latest["turn_id"] == done["due_turn_id"]
    assert len(client.get("/v2/notifications").json()["items"]) == 2


def test_unscheduled_todo_adds_time_in_place_and_can_change_or_cancel(owner_app, monkeypatch):
    app, client = owner_app
    todo = send(client, "Fairy，待办：买菜").get("reminder", {})
    assert todo.get("state") == "created" and todo["remind_at"] is None
    assert todo["title"] == "买菜" and todo["subtype"] == "todo"
    assert dispatch_at(app, monkeypatch, datetime.now(timezone.utc) + timedelta(days=1)) == []
    other = client.post("/v2/sessions", json={}).json()["session_id"]
    assert send(client, "改到后天下午四点", sid=other).get("reminder") is None
    schedule = send(client, "明早七点提醒我")["reminder"]
    assert schedule["state"] == "rescheduled" and schedule["card_id"] == todo["card_id"]
    assert "07:00" in schedule["remind_at"]
    moved = send(client, "改到早上八点")["reminder"]
    assert moved["card_id"] == todo["card_id"] and "08:00" in moved["remind_at"]
    latest = history(client)
    assert [m["card_reminder"]["title"] for m in latest if m["card_reminder"]] == ["买菜"]
    assert send(client, "取消这个待办")["reminder"]["state"] == "cancelled"
    card, = client.get("/v2/cards").json()
    assert card["status"] == "cancelled" and not card["remind_at"]
    assert history(client)[-1]["card_reminder"]["state"] == "cancelled"


def test_ambiguous_todo_clarifies_then_uses_selected_time(owner_app):
    _, client = owner_app
    draft = send(client, "添加待办：交材料，明天三点提醒我").get("reminder", {})
    assert draft.get("state") == "pending" and draft["subtype"] == "todo"
    assert not client.get("/v2/cards").json()
    follow = send(client, "下午")["reminder"]
    assert follow["subtype"] == "todo" and "15:00" in follow["remind_at"]
    assert follow["title"] == "交材料"


def test_incomplete_todo_requests_clarify_then_create_one_card(owner_app):
    _, client = owner_app
    title = send(client, "帮我添加一条待办事项")["reminder"]
    assert title["state"] == "pending" and title["awaiting_title"] and title["title"] == ""
    assert not client.get("/v2/cards").json()
    first = send(client, "买牛奶")["reminder"]
    assert first["title"] == "买牛奶" and first["remind_at"] is None and first["subtype"] == "todo"
    scheduled = send(client, "明天三点提醒我")["reminder"]
    assert scheduled["state"] == "pending"
    confirmed = send(client, "下午")["reminder"]
    assert confirmed["card_id"] == first["card_id"] and "15:00" in confirmed["remind_at"]
    assert len(client.get("/v2/cards").json()) == 1


def test_todo_suffix_commands_and_partial_dates(owner_app):
    _, client = owner_app
    todo = send(client, "请帮我把买菜加入待办")["reminder"]
    assert todo["title"] == "买菜" and todo["remind_at"] is None
    partial = send(client, "待办：明天下午交报告")["reminder"]
    assert partial["state"] == "pending" and partial["title"] == "交报告"
    confirmed = send(client, "三点")["reminder"]
    assert "15:00" in confirmed["remind_at"] and confirmed["subtype"] == "todo"
    assert len(client.get("/v2/cards").json()) == 2


def test_stale_confirmation_cannot_replace_a_completed_todo(owner_app):
    _, client = owner_app
    send(client, "记个待办，交报告")
    card, = client.get("/v2/cards").json()
    pending = send(client, "明天三点提醒我")["reminder"]
    assert pending["state"] == "pending"
    done = respond(client, card, "complete").raise_for_status().json()
    reply = send(client, "下午")
    assert reply.get("reminder") is None and "变化" in reply["reply"]
    assert client.get("/v2/cards").json() == [done]


def test_new_direct_timed_todo_works_without_replaying_old_todos(owner_app, monkeypatch):
    app, client = owner_app
    due = datetime.now(timezone.utc) + timedelta(hours=1)
    data = {"title": "采购", "text": "采购", "subtype": "todo", "remind_at": due.isoformat()}
    card = client.post("/v2/cards", json=data, headers={"Idempotency-Key": "timed"}).raise_for_status().json()
    with app.state.db.tx() as session:
        app.state.db.add(session, "owner", "card", {**data, "remind_at": "2020-01-01T00:00:00Z"})
    assert dispatch_at(app, monkeypatch, due) == [card["id"]]


def test_cancel_before_due_and_card_response_validation(owner_app, monkeypatch):
    app, client = owner_app
    turn = send(client, "明天七点喊我起床")["reminder"]
    card, = client.get("/v2/cards").json()
    assert respond(client, card, "snooze").status_code == 422
    assert respond(client, card, "snooze", minutes=0).status_code == 422
    assert respond(client, card, "complete", minutes=10).status_code == 422
    assert respond(client, card, "cancel").json()["status"] == "cancelled"
    assert dispatch_at(app, monkeypatch, datetime.fromisoformat(turn["remind_at"])) == []
    assert history(client)[-1]["wake_reminder"] is None
    note = client.post("/v2/cards", json={"title": "随手记", "text": "文字"},
                       headers={"Idempotency-Key": "note"}).json()
    assert respond(client, note, "complete").status_code == 422


def test_concurrent_workers_and_clients_apply_once_per_schedule_and_revision(owner_app):
    app, client = owner_app
    overdue = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    card = app.state.service.custom_card("交材料", "交材料", "reminder", overdue, "new")
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(worker.dispatch_due_reminders, [app.state.db] * 2))
        assert sorted(results) == [[], [card["id"]]]
        # Clients can use their original revision after delivery. Only one decision wins.
        results = list(pool.map(lambda action: respond(client, card, action).status_code, ["complete", "cancel"]))
    assert sorted(results) == [200, 409]
    assert client.get("/v2/cards").json()[0]["revision"] == card["revision"] + 1
    assert len(client.get("/v2/notifications").json()["items"]) == 1


def test_owner_card_actions_cannot_be_run_by_paired_devices(owner_app):
    _, client = owner_app
    send(client, "记个待办，买牛奶")
    card, = client.get("/v2/cards").json()
    paired = client.post("/v2/devices", json={"name": "test"}, headers={"Idempotency-Key": "pair"}).json()
    client.headers["Authorization"] = "Bearer " + paired["token"]
    assert respond(client, card, "complete").status_code == 403


@pytest.mark.parametrize("words", [
    "别加待办：交作业", "她说，帮我记个待办买牛奶", "翻译：添加待办买菜",
    "你可以创建待办吗", "待办事项怎么用", "我今天的待办还没做完", "提醒我不要加待办是什么意思",
    "请不要把买菜加入待办", "添加待办有什么要求", "添加待办是什么意思", "添加待办这句话",
])
def test_todo_negations_questions_and_quotes_do_not_add_cards(words):
    from fairy.chat_reminders import todo_parts
    assert todo_parts(words) is None


def test_voice_duration_persisted_in_history_for_assistant_audio(owner_app):
    app, client = owner_app
    service = app.state.service
    turn = service.start_turn("发条语音", "test")
    service.finish_turn(turn["id"], text="你好", metadata={"reply_type": "audio", "reply_voice_seconds": 4})
    user, assistant = history(client)
    assert assistant["voice_seconds"] == 4 and user["voice_seconds"] is None


def test_return_to_original_wake_time_shows_one_current_alarm(owner_app):
    _, client = owner_app
    for words in ("明天七点喊我起床", "改到早上八点", "改到早上七点"):
        assert send(client, words)["reminder"]["wake_up"]
    rows = history(client)
    assert [row for row in rows if row["wake_reminder"]] == [rows[-1]]
    assert [row for row in rows if row["card_reminder"]] == [rows[-1]]
