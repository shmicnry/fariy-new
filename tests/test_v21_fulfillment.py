"""An owner's scheduled delivery is independent of idle conversation, with real contact limits."""
import json
from datetime import timedelta

import pytest

from fairy import briefings, initiative, outlook
from fairy.service import Service
from fairy.store import Record
from tests.test_briefings import SUBSCRIBE, load_news
from tests.test_chat_todos import send
from tests.test_outlook import diary


def subscribed(diary, monkeypatch, *, words=SUBSCRIBE, **preferences):
    db, client, clock = diary
    load_news(diary, monkeypatch)
    initiative.set_preferences(db, enabled=True, **preferences)
    turn = send(client, words)
    assert turn["model_route"]["daily_brief"]
    return db, client, clock[0], turn["id"]


def status(db, at):
    with db.sessions() as s:
        return briefings.fulfillment(s, at)


@pytest.mark.parametrize("mode", ["limited", "adaptive"])
def test_unrelated_reminder_does_not_gate_or_become_the_source(diary, monkeypatch, mode):
    db, client, at, origin = subscribed(diary, monkeypatch, contact_mode=mode)
    other = client.post("/v2/sessions", json={}).json()["session_id"]
    receipt = send(client, "明天08:30提醒我出发去公司", sid=other)
    assert receipt["reminder"]["state"] == "created"
    rid = initiative.publish_due(db, at)
    assert rid
    with db.sessions() as s:
        payload = json.loads(s.get(Record, rid).payload)
        assert payload["session_id"] == "legacy"
        assert payload["model_route"]["source_turn_id"] == origin
        assert receipt["id"] not in payload["source_ids"]
        assert initiative.deliverable(s, rid, now=at)
    evidence = status(db, at)
    assert evidence["state"] == "posted" and "聊天" in evidence["detail"]
    assert "出发" not in str(evidence) and "送达未知" in str(evidence)
    assert not initiative.publish_due(db, at + timedelta(minutes=15))


def test_status_is_bound_to_the_edition_and_receipt(diary, monkeypatch):
    db, client, at, origin = subscribed(diary, monkeypatch)
    assert status(db, at - timedelta(minutes=1))["state"] == "scheduled"
    assert status(db, at)["state"] == "pending"
    rid = initiative.publish_due(db, at)
    with db.tx() as s:
        row = s.scalar(initiative._records("initiative_delivery"))
        row.status = "completed"
        row.payload = json.dumps(dict(json.loads(row.payload), attempts={"device": {"result": "invalid"}}))
    assert "已受理" not in str(status(db, at))
    with db.tx() as s:
        row = s.scalar(initiative._records("initiative_delivery"))
        row.payload = json.dumps(dict(json.loads(row.payload), attempts={"device": {"result": "sent"}}))
    assert "已受理" in str(status(db, at)) and "送达未知" in str(status(db, at))
    with db.tx() as s:
        row = s.get(Record, rid)
        row.payload = json.dumps(dict(json.loads(row.payload), hidden_roles=["assistant", "user"]))
    assert status(db, at)["state"] != "posted"
    send(client, "每天12:20给我发新闻简报")
    later = at + timedelta(minutes=20)
    assert status(db, later)["state"] != "posted"
    assert not initiative.publish_due(db, later)
    send(client, "取消每日简报")
    assert not status(db, later)


@pytest.mark.parametrize("change,reason", [
    ({"daily_limit": 0}, "额度"), ({"weekly_limit": 0}, "额度"),
    ({"quiet_start": "11:00", "quiet_end": "14:30"}, "静默"),
    ({"enabled": False}, "未开启"),
])
def test_last_observed_block_retained_after_window_without_late_delivery(diary, monkeypatch, change, reason):
    db, _, at, _ = subscribed(diary, monkeypatch)
    initiative.set_preferences(db, **change)
    assert not initiative.publish_due(db, at)
    blocked = status(db, at)
    assert blocked["state"] == "blocked" and reason in blocked["detail"]
    end = at + timedelta(hours=2)
    assert not initiative.publish_due(db, end)
    missed = status(db, end)
    assert missed["state"] == "missed" and reason in missed["detail"]
    assert reason not in status(db, at + timedelta(days=1))["detail"]
    with db.sessions() as s:
        assert not s.scalar(initiative._records("initiative_attempt"))


def test_sensitive_context_remains_private_then_brief_recovers(diary, monkeypatch):
    db, client, at, origin = subscribed(diary, monkeypatch)
    send(client, "明天08:30提醒我带病历")
    assert not initiative.publish_due(db, at)
    state = status(db, at)
    assert state["state"] == "blocked" and "隐私" in state["detail"] and "病历" not in str(state)
    other = client.post("/v2/sessions", json={}).json()["session_id"]
    assert "隐私" not in send(client, "查看每日简报", sid=other)["reply"]
    send(client, "明天08:30提醒我带伞")
    assert initiative.publish_due(db, at + timedelta(minutes=15))
    with db.tx() as s:
        row = s.get(Record, origin)
        row.payload = json.dumps(dict(json.loads(row.payload), hidden_roles=["user"]))
    assert status(db, at) is None


def test_empty_news_retries_without_spending_budget(diary, monkeypatch):
    db, client, at, _ = subscribed(diary, monkeypatch)
    service = Service(db)
    turn = service.start_turn("你好呀", "test-chat", owner_chat=True)
    service.finish_turn(turn["id"], text="你好。")
    monkeypatch.setattr(initiative, "_suggestion", lambda *_: pytest.fail("待发简报应优先于闲聊"))
    with db.tx() as s:
        row = outlook._row(s)
        old = outlook._data(row)
        outlook._save(db, s, row, dict(old, articles=[]))
    assert not initiative.publish_due(db, at)
    assert "报道" in status(db, at)["detail"]
    assert "报道" in send(client, "查看每日简报")["reply"]
    with db.tx() as s:
        row = outlook._row(s)
        data = outlook._data(row)
        assert data["revision"] == old["revision"]
        outlook._save(db, s, row, dict(data, articles=old["articles"]))
    assert initiative.publish_due(db, at + timedelta(minutes=25))
    assert status(db, at + timedelta(minutes=25))["state"] == "posted"


def test_adaptive_respects_cooldown_but_does_not_require_reply_to_previous_day(diary, monkeypatch):
    db, _, at, _ = subscribed(diary, monkeypatch, contact_mode="adaptive")
    with db.tx() as s:
        attempt = db.add(s, "owner", "initiative_attempt", {"key": "old"})
        attempt.created_at = (at - timedelta(minutes=5)).isoformat()
    assert not initiative.publish_due(db, at)
    assert status(db, at)["state"] == "blocked"
    with db.tx() as s:
        s.get(Record, attempt.id).created_at = (at - timedelta(days=1)).isoformat()
    assert initiative.publish_due(db, at)


def test_midnight_keeps_the_original_edition_and_start_day(diary, monkeypatch):
    db, _, at, _ = subscribed(diary, monkeypatch, words="每天23:30给我发新闻简报", quiet_mode="off")
    next_day = at + timedelta(hours=12, minutes=5)
    assert initiative.publish_due(db, next_day)
    assert status(db, next_day)["state"] == "posted"
    assert not initiative.publish_due(db, next_day + timedelta(minutes=20))


def test_reminder_with_private_evidence_does_not_enable_contact(diary, monkeypatch):
    db, client, at, _ = subscribed(diary, monkeypatch)
    receipt = send(client, "明天08:30提醒我带伞")
    with db.tx() as s:
        statement = s.get(Record, receipt["evidence_id"])
        statement.payload = json.dumps(dict(json.loads(statement.payload), private=True))
    assert not initiative.publish_due(db, at)
    assert "隐私" in status(db, at)["detail"]


def test_confirmation_only_mentions_an_actual_replacement(diary, monkeypatch):
    db, client, _ = diary
    load_news(diary, monkeypatch)
    initiative.set_preferences(db, enabled=True)
    prompt = "每天九点左右给我发新闻简报"
    draft = send(client, prompt)["reply"]
    assert "确认" in draft and "替换" not in draft
    assert "已设置" in send(client, "确认")["reply"]
    assert "替换" in send(client, prompt)["reply"]
