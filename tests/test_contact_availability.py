"""Temporary availability comes only from current, visible owner statements."""

import json
from datetime import UTC, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import text

from fairy.service import Service
from fairy.store import Record
from tests.test_initiative import NOW, chat, initiative_env as initiative_env


def until(env, current=NOW):
    from fairy.contact_availability import busy_until

    with env[1].sessions() as s:
        s.execute(text("SET TRANSACTION READ ONLY"))
        return busy_until(s, current)


@pytest.mark.parametrize("words, hours", [
    ("我最近很忙。", 24), ("我这几天有点忙", 24), ("先别打扰我", 24),
    ("等我忙完再找我！", 24), ("我现在很忙，先别打扰我", 24),
    ("Fairy，先别打扰我。", 24), ("我正在开会，等我忙完了再找我", 24),
    ("我要开会了", 2), ("我正在开会", 2), ("我现在有点忙", 2),
])
def test_uses_statement_time_and_expires_without_writes(env, words, hours):
    chat(env, words, hours=1)
    end = NOW + timedelta(hours=hours - 1)
    result = until(env, NOW.astimezone(timezone(timedelta(hours=8))))
    assert result == end and result.tzinfo is UTC
    assert until(env, end - timedelta(microseconds=1)) == end
    assert until(env, end) is None


def test_conversation_and_a_shorter_signal_do_not_lift_a_pause(env):
    chat(env, "等我忙完再找我", hours=5)
    chat(env, "我要开会了", hours=3)
    for _ in range(35):
        chat(env, "可以帮我个忙吗？", hours=1)
    chat(env, "我有空了", hours=-1)  # server clock has not reached this turn
    assert until(env) == NOW + timedelta(hours=19)


@pytest.mark.parametrize("recovery", [
    "我忙完了", "我有空了！", "我已经忙完了", "我开完会了", "我现在有空了，可以来找我了",
])
def test_explicit_recovery_wins_across_topics_until_a_new_signal(env, recovery):
    i, db, _ = env
    chat(env, "我最近很忙", hours=5)
    with db.tx() as s:
        other = db.add(s, "owner", "chat_session", {"title": "新话题"})
    chat((i, db, other.id), recovery, hours=2)
    assert until(env) is None
    chat(env, "我要开会了", hours=1)
    assert until(env) == NOW + timedelta(hours=1)


def test_neither_pause_nor_recovery_is_inferred_from_ambiguous_text_or_commands(env):
    for words in ("我最近不忙", "我最近很忙吗", "我要开会了？", "同事说我最近很忙", "「先别打扰我」",
                  "翻译：先别打扰我", "等我忙完再找我，好吗", "如果我最近很忙", "我昨天很忙",
                  "我明天要开会了", "请提醒我开会", "今天先别打扰我", "别主动联系我"):
        chat(env, words, hours=1)
    assert until(env) is None
    chat(env, "先别打扰我", hours=0.5)
    for words in ("我还没忙完", "我有空了？", "他说我忙完了", "我忙完了再说", "“我有空了”", "我有空了才怪"):
        chat(env, words, hours=0.25)
    assert until(env) == NOW + timedelta(hours=23.5)


@pytest.mark.parametrize("change", [
    {"owner_chat": False}, {"call_only": True}, {"media_type": "audio"}, {"asr_text": "我忙完了"},
    {"cognition": {"perception": {"channel": "audio"}}}, {"hidden_roles": ["user"]},
    {"cognition": {"perception": {"channel": "text", "evidence_id": "other"}}},
    {"private": True}, {"practice": {"mode": "test"}}, {"reminder": {"state": "created"}},
    {"model_route": {"provider": "home"}}, {"model_route": {"provider": "learning"}},
    {"quality": {"rating": "disputed"}}, {"source_ids": []}, {"session_id": str(uuid4())},
])
def test_ineligible_recovery_never_cancels_a_real_pause(env, change):
    chat(env, "先别打扰我", hours=5)
    recovery = chat(env, "我忙完了", hours=1)
    with env[1].tx() as s:
        turn = s.get(Record, recovery)
        turn.payload = json.dumps({**json.loads(turn.payload), **change})
    assert until(env) == NOW + timedelta(hours=19)


@pytest.mark.parametrize("change", ["deleted", "topic", "private_topic", "mismatch", "private_evidence", "forgotten"])
def test_withdrawal_or_loss_of_evidence_takes_effect_immediately(env, change):
    _, db, sid = env
    tid = chat(env, "我最近很忙")
    assert until(env)
    with db.tx() as s:
        turn, topic = s.get(Record, tid), s.get(Record, sid)
        evidence = s.get(Record, json.loads(turn.payload)["evidence_id"])
        if change == "deleted":
            turn.status = "deleted"
        elif change == "topic":
            topic.status = "deleted"
        elif change == "private_topic":
            topic.payload = json.dumps({"private": True})
        elif change == "forgotten":
            db.add(s, "owner", "memory_policy", {"suppressed_source_ids": [evidence.id]})
        else:
            update = {"private": True} if change == "private_evidence" else {"text": "原话并非如此"}
            evidence.payload = json.dumps({**json.loads(evidence.payload), **update})
    assert until(env) is None


def test_adaptive_dispatch_defers_a_due_anniversary_without_spending_it(env, monkeypatch):
    initiative, db, sid = env
    service = Service(db)
    monkeypatch.setattr(initiative, "_clock", lambda value=None: value or NOW)
    initiative.set_preferences(db, enabled=True, contact_mode="adaptive")
    with db.tx() as s:
        db.add(s, "owner", "card", {"title": "出游纪念日", "subtype": "anniversary",
                                    "remind_at": NOW.isoformat(), "session_id": sid})

    def say(words, minutes_ago):
        turn = service.start_turn(words, str(uuid4()), owner_chat=True, session_id=sid)
        service.finish_turn(turn["id"], text="收到", metadata={"provider": "ollama"})
        with db.tx() as s:
            row = s.get(Record, turn["id"])
            row.created_at = (NOW - timedelta(minutes=minutes_ago)).isoformat()
            row.payload = json.dumps({**json.loads(row.payload), "finished_at": row.created_at})

    say("我要开会了", 60)
    say("今天是星期几", 45)
    assert initiative.contact_status(db)[1] == "busy"
    assert initiative.publish_due(db) is None
    assert not service.list("initiative_attempt")
    say("我有空了", 30)
    assert initiative.contact_status(db)[1] is None
    assert initiative.publish_due(db)
    assert initiative.feed(db)[0]["trigger"] == "anniversary"
