"""Private call transcripts must never become proactive messages in chat."""

import json
from datetime import timedelta
from uuid import uuid4

import pytest

from fairy.service import Service
from fairy.store import Record
from tests.test_initiative import NOW, chat, initiative_env as initiative_env


def call(env, words, hours=5):
    _, db, sid = env
    svc = Service(db)
    turn = svc.start_turn(words, str(uuid4()), session_id=sid, owner_chat=True,
                          call_only=True, perception_channel="audio")
    svc.finish_turn(turn["id"], text="收到。")
    with db.tx() as s:
        row = s.get(Record, turn["id"])
        row.created_at = (NOW - timedelta(hours=hours)).isoformat()
        row.payload = json.dumps({**json.loads(row.payload), "finished_at": row.created_at})
    return turn["id"]


@pytest.mark.parametrize("mode", ["limited", "adaptive"])
def test_only_text_can_start_a_chat_followup_even_after_switching_topics(env, mode):
    i, db, sid = env
    i.set_preferences(db, enabled=True, contact_mode=mode)
    call(env, "我准备练吉他，下次再聊")
    i.reflect_idle(db, NOW)
    assert not i.publish_due(db, NOW)
    with db.tx() as s:
        other = db.add(s, "owner", "chat_session", {"title": "散步"})
    chat((i, db, other.id), "今天去散步了", hours=3)
    assert not i.publish_due(db, NOW)
    assert not Service(db).list("initiative_attempt")
    assert i.reserve_call_followup(db, sid, NOW)
    original = chat(env, "我准备学钢琴，下次再聊", hours=3)
    assert i.reflect_idle(db, NOW)
    assert i.publish_due(db, NOW)
    item, = i.feed(db)
    assert item["source_turn_id"] == original and "吉他" not in item["message"]


def test_old_mixed_reflection_cannot_be_published_replayed_or_delivered(env):
    i, db, _ = env
    i.set_preferences(db, enabled=True)
    private = call(env, "你会弹吉他吗")
    chat(env, "我准备学弹琴，下次再聊", hours=3)
    assert i.reflect_idle(db, NOW)
    reflection, = Service(db).list("chat_reflection")
    mid = i.publish_due(db, NOW)
    assert mid
    with db.tx() as s:
        row = s.get(Record, reflection["id"])
        data = json.loads(row.payload)
        data["source_ids"].append(private)
        row.payload = json.dumps(data)
    assert i.feed(db) == []
    with db.sessions() as s:
        assert not i.deliverable(s, mid, now=NOW)
        assert not Service(db).snapshot_source_valid(s.get(Record, mid), 1, s)
    with db.tx() as s:
        i.revoke_derived(db, s, [private])
    assert not Service(db).list("initiative_delivery")


def test_implicit_text_study_cannot_quote_a_recent_private_call(env, monkeypatch):
    i, db, sid = env
    monkeypatch.setattr(i, "_clock", lambda value=None: value or NOW)
    call(env, "你会弹吉他吗", hours=0.1)
    service = Service(db)
    text = service.start_turn("你去学一下", str(uuid4()), owner_chat=True, session_id=sid)
    result = service.finish_turn(text["id"], study_topic="")
    assert "吉他" not in result["reply"]
    assert not service.list("chat_reflection")


def test_call_only_does_not_resume_an_unanswered_contact_or_seed_a_new_one(env):
    i, db, _ = env
    i.set_preferences(db, enabled=True, contact_mode="adaptive")
    chat(env, "我准备学法语，下次再聊")
    assert i.reflect_idle(db, NOW)
    assert i.publish_due(db, NOW)
    call(env, "我有空了", hours=-1)
    with db.tx() as s:
        db.add(s, "owner", "card", {"title": "周年", "subtype": "anniversary", "remind_at": NOW.isoformat()})
    later = NOW + timedelta(hours=5)
    assert not i.publish_due(db, later)
    chat(env, "我有空了", hours=-2)
    assert i.publish_due(db, later)


@pytest.mark.parametrize("reflect", [False, True])
def test_normal_chat_prompt_does_not_contain_mobile_call_or_its_reflection(tmp_path, monkeypatch, reflect):
    from datetime import datetime, timezone
    import httpx
    from fastapi.testclient import TestClient
    from fairy import initiative
    from fairy.app import create_app
    from tests.db import postgres_url
    from tests.test_p1 import local, post

    requests = []
    def record(request):
        requests.append(json.loads(request.content)["messages"])
        return local()
    monkeypatch.setenv("FAIRY_OLLAMA_MODEL", "fixture")
    app = create_app(postgres_url(tmp_path), token="test", transport=httpx.MockTransport(record))
    c = TestClient(app, headers={"Authorization": "Bearer test"})
    svc = app.state.service
    only = svc.start_turn("我准备练钢琴和弦，用海棠树作代号", "call", session_id="legacy",
                          owner_chat=True, call_only=True, perception_channel="audio")
    svc.finish_turn(only["id"], text="我记得海棠树")
    now = datetime.now(timezone.utc)
    with app.state.db.tx() as s:
        row = s.get(Record, only["id"])
        row.created_at = (now - timedelta(minutes=17)).isoformat()
        row.payload = json.dumps({**json.loads(row.payload), "finished_at": row.created_at})
    if reflect:
        assert initiative.reflect_idle(app.state.db, now)
    body = post(c, "turns", {"text": "我们接着聊钢琴和弦吧", "session_id": "legacy"}).raise_for_status().json()
    assert body["status"] == "completed" and requests
    assert "海棠树" not in str(requests) and only["id"] not in body["source_ids"]
    context, snapshot = svc.model_context("继续", session_id="legacy", include_calls=True)
    assert only["id"] in snapshot and "海棠树" in str(context["entries"])
