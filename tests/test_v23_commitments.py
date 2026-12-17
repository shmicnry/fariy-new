"""Revisions, contact competition and portable restores use isolated owner data."""
import asyncio
import json
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock
from uuid import uuid4

import pytest

from fairy import desktop_control, home_tasks, initiative, language_profile
from fairy.service import Service
from fairy.store import Record, view
from scripts import fairy_home as portable
from tests.test_chat_todos import dispatch_at, send
from tests.test_home_tasks import change, post, queue
from tests.test_outlook import diary
from tests.test_plan_v17 import DEPARTURE
from tests.test_todo_groups import cards
from tests.test_v21_fulfillment import subscribed


def speak(app, words, scope="call-A"):
    return asyncio.run(app.state.duplex.run_turn(
        words, uuid4().hex, owner_chat=True, call_only=True, reminder_scope=scope,
        perception_channel="audio", routing="local_only", timezone_name="Asia/Shanghai",
    ))


def test_appointment_revised_by_event_not_by_alarm(owner_app, monkeypatch):
    app, client = owner_app
    assert send(client, DEPARTURE)["reminder"]["state"] == "pending"
    ack = send(client, "是早上，提前十五分钟提醒我", "create")
    assert "08:15" in ack["reply"] and "08:30" in ack["reply"]
    assert send(client, "是早上，提前十五分钟提醒我", "create")["id"] == ack["id"]
    card, = cards(client)
    moved = send(client, "改成九点出发", "update")
    assert moved["reminder"]["state"] == "rescheduled"
    assert send(client, "改成九点出发", "update")["id"] == moved["id"]
    revised, = cards(client)
    assert revised["id"] == card["id"] and revised["revision"] == card["revision"] + 1
    assert revised["remind_at"][11:16] == "08:45" and revised["text"].startswith("09:00")
    assert not dispatch_at(app, monkeypatch, datetime.fromisoformat(card["remind_at"]))
    assert send(client, "不去了，取消这次提醒")["reminder"]["state"] == "cancelled"
    assert not dispatch_at(app, monkeypatch, datetime.fromisoformat(revised["remind_at"]))


def test_fixed_alarm_does_not_move_with_event(owner_app):
    _, c = owner_app
    send(c, DEPARTURE)
    send(c, "改到08:15")
    send(c, "确认")
    before, = cards(c)
    reply = send(c, "改成九点出发")
    assert "08:15" in reply["reply"] and "未" in reply["reply"]
    assert cards(c) == [before]
    assert send(c, "取消这次提醒")["reminder"]["state"] == "cancelled"


def test_departure_handoff_requires_explicit_request(owner_app):
    app, client = owner_app
    plan = speak(app, DEPARTURE)
    assert plan["reminder"]["state"] == "pending"
    send(client, "确认")
    assert not cards(client)
    speak(app, DEPARTURE)
    speak(app, "是早上，提前十五分钟提醒我")
    card, = cards(client)
    handoff = speak(app, "转到聊天继续")
    assert handoff["reminder"]["card_id"] == card["id"]
    assert handoff["reminder"]["state"] != "created"
    assert set(handoff["reminder"]) <= {
        "state", "card_id", "card_revision", "title", "remind_at", "event_title", "event_at", "timezone", "subtype",
    }
    reply = send(client, "改成九点出发")
    assert reply["reminder"]["card_id"] == card["id"]
    assert "08:45" in reply["reply"]


def test_different_call_cannot_confirm_old_draft(owner_app):
    app, client = owner_app
    speak(app, DEPARTURE)
    speak(app, "确认", "call-B")
    assert not cards(client)
    send(client, DEPARTURE)
    speak(app, "早上", "call-C")
    assert not cards(client)


@pytest.mark.parametrize("words", ["我爸说他明天八点半出发", "我爸说，明天早上八点提醒我出发", "转述我明天八点半要出发", "我爸说‘明天早上八点半叫我’"])
def test_retelling_cannot_become_a_proposal(owner_app, words):
    app, c = owner_app
    send(c, words)
    send(c, "好的")
    speak(app, words)
    speak(app, "确认")
    assert not cards(c)


@pytest.mark.parametrize("mode", ["adaptive", "limited"])
def test_social_contact_reserves_upcoming_brief(diary, monkeypatch, mode):
    db, c, at, _ = subscribed(diary, monkeypatch, contact_mode=mode, daily_limit=1)
    service = Service(db)
    turn = service.start_turn("你好呀", "last", owner_chat=True)
    service.finish_turn(turn["id"], text="你好。")
    monkeypatch.setattr(initiative, "_suggestion", lambda *_: pytest.fail("应为即将到点的简报留出联系机会"))
    assert not initiative.publish_due(db, at - timedelta(minutes=5))
    assert initiative.publish_due(db, at)
    assert not initiative.publish_due(db, at + timedelta(minutes=5))


def test_portable_restore_fences_unconfirmed_alarms_and_access(owner_app):
    app, client = owner_app
    send(client, "明天08:15提醒我买菜")
    alarm, = cards(client)
    db = app.state.db
    with db.tx() as s:
        device = db.add(s, "owner", "device", {"token_hash": "synthetic"})
        db.add(s, "language_private", "profile", {"enabled": True, "revision": 7, "corrections": []})
        portable._fence_tasks(db, s)
    assert not language_profile.snapshot(db)["enabled"]
    with db.sessions() as s:
        assert s.get(Record, alarm["id"]).status != "active"
        restored = s.get(Record, device.id)
        assert restored.status == "revoked" and "token_hash" not in view(restored)


def test_later_observation_does_not_prove_earlier_dispatch(queue, monkeypatch):
    home, client = queue
    action = Mock(side_effect=RuntimeError("connection lost"))
    monkeypatch.setattr(home, "run", action)
    task = post(client, kind="activity", activity="game", application="Chess", action="open").json()
    change(client, task, "approve").raise_for_status()
    lost = home_tasks.tick(home)
    assert lost["status"] == "unknown" and not lost.get("goal_observed_at")

    def observe(app, age=0):
        now = (datetime.now(UTC) - timedelta(seconds=age)).isoformat()
        with home.db.tx() as s:
            home.db.add(s, "owner", "home_activity", dict(
                application=app, activity="desktop", action="observe", verification="foreground_observed",
                autonomous=False, desktop_revision=desktop_control.state(s)[1], desktop_started_at=now, finished_at=now,
            ), status="completed")
        return now

    for app, age in [("Chess", 300), ("Calculator", 0)]:
        observe(app, age)
        lost = change(client, lost, "recheck").raise_for_status().json()
        assert lost["status"] == "unknown" and not lost.get("goal_observed_at")
    when = observe("Chess")
    reconciled = change(client, lost, "recheck").raise_for_status().json()
    assert reconciled["goal_observed_at"] == when and reconciled["status"] == "unknown"
    assert not reconciled["result_id"] and home_tasks.tick(home) is None and action.call_count == 1
    with home.db.tx() as s:
        desktop_control.set_paused(home.db, s, True, desktop_control.state(s)[1])
    assert not change(client, reconciled, "recheck").json().get("goal_observed_at")


def test_cancelled_alarm_replay_on_old_copy_and_legacy_manifest(owner_app, tmp_path):
    app, c = owner_app
    send(c, "明天08:15提醒我买菜")
    alarm, = cards(c)
    send(c, "取消这次提醒")
    db = app.state.db
    path = tmp_path / "withdrawals.json"
    checksum = portable.export_revocations(db.engine.url.render_as_string(hide_password=False), path)["sha256"]
    groups = portable._revocations(path, checksum)
    assert groups["cancelled_cards"] == [alarm["id"]] and "买菜" not in path.read_text()
    with db.tx() as s:
        original = s.get(Record, alarm["id"])
        original.status = "active"
        portable._fence_tasks(db, s, groups)
        portable._apply_withdrawals(db, s, groups)
        assert original.status == "cancelled"
    old = {"format": "fairy-revocations-v3", **groups}
    old.pop("cancelled_cards")
    path.write_text(json.dumps(old))
    assert "cancelled_cards" not in portable._revocations(path, portable.file_sha256(path))


def test_call_edit_and_cancellation_use_the_same_card(owner_app):
    app, c = owner_app
    speak(app, DEPARTURE)
    speak(app, "是早上提前十五分钟提醒我")
    before, = cards(c)
    speak(app, "改成九点出发")
    after, = cards(c)
    assert after["id"] == before["id"] and after["remind_at"][11:16] == "08:45"
    assert speak(app, "不去了取消这次提醒")["reminder"]["state"] == "cancelled"


def test_no_receipt_and_missing_data_use_the_same_gap_contract(owner_app):
    app, c = owner_app
    missing = speak(app, "转到聊天继续")
    assert missing["model_route"]["gap"]["state"] == "unverified"
    assert not missing.get("reminder") and not cards(c)
    response = send(c, "我当前余额是多少？")
    assert response["model_route"]["gap"]["state"] == "unverified"
    assert "实时账户" in response["reply"]


def test_duplex_without_device(owner_app):
    from tests.test_language_calls import session
    app, client = owner_app
    async def run():
        actual = app.state.duplex.run_turn
        call, ask, _ = session(app)
        call.runtime.run_turn = actual
        call.turn_options["timezone_name"] = "Asia/Shanghai"
        try:
            assert "08:30" in await ask(DEPARTURE)
            assert "08:15" in await ask("是早上提前十五分钟提醒我")
            assert "原话题" in await ask("转到聊天继续")
        finally:
            call.close()
    asyncio.run(run())
    first, = cards(client)
    assert "08:45" in send(client, "改成九点出发")["reply"]
    assert send(client, "不去了取消这次提醒")["reminder"]["card_id"] == first["id"]


def test_cross_midnight_receipt_keeps_event_date():
    from fairy.chat_schedule import _receipt
    saved = dict(state="rescheduled", title="00:10 出发", event_title="出发",
                 event_at="2031-05-09T00:10:00+08:00", remind_at="2031-05-08T23:55:00+08:00")
    for previous in (True, False):
        line = _receipt(saved, previous=previous)
        assert "05月08日 23:55" in line and "05月09日 00:10" in line
