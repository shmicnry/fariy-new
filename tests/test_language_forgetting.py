"""Language teaching and answers informed by a correction stay out of later prompts."""
import json

from fastapi import HTTPException
import pytest
from sqlalchemy import select

from fairy import initiative
from fairy.memories import MemoryService
from fairy.store import Event, Record, Request, Store
from fairy.turn_cognition import prior_episode, topical_anchors
from tests.db import postgres_url
from tests.test_turn_cognition import chat


@pytest.fixture
def service():
    db = Store(postgres_url())
    yield MemoryService(db)
    db.engine.dispose()


def test_teaching_redacts_storage_without_collapsing_idempotency(service):
    words = "以后我说茗茶阁，指的是明茶阁"
    options = dict(key="teach", media_type="audio", asr_text="识别出的词条", owner_chat=True,
                   private_language=True)
    turn = service.start_turn(words, **options)
    assert turn["text"] == "管理语言习惯" and "asr_text" not in turn
    service.finish_turn(turn["id"], text="已更新用词。", metadata={"provider": "language"})
    replay = service.start_turn(words, **options)
    assert replay["_replayed"] and replay["id"] == turn["id"]
    for other, transcript in [(words + "甲", options["asr_text"]), (words, "另一个词")]:
        with pytest.raises(HTTPException) as exc:
            service.start_turn(other, **{**options, "asr_text": transcript})
        assert exc.value.status_code == 409 and exc.value.detail == "idempotency_key_reused_with_different_body"
    with service.db.sessions() as s:
        assert json.loads(s.get(Record, turn["evidence_id"]).payload)["text"] == "管理语言习惯"
        rows = [json.loads(raw) for field in (Record.payload, Request.result, Event.payload)
                for raw in s.scalars(select(field))]
        for term in ("茗茶阁", "明茶阁", "识别出的词条"):
            assert term not in str(rows)


@pytest.mark.parametrize("route", [
    {"provider": "language"}, {"provider": "ollama", "language_hint": True},
])
def test_private_language_not_replayed_in_same_topic_or_cross_topic(service, route):
    with service.db.tx() as s:
        topic = service.db.add(s, "owner", "chat_session", {"title": "测试"}).id

    def record(key, suffix, metadata):
        turn = service.start_turn("周日我们去青石桥观鸟，" + suffix, key, session_id=topic, owner_chat=True)
        return service.finish_turn(turn["id"], text="刚刚看到" + suffix, metadata=metadata)

    ordinary = record("kept", "看到了一只白鹭。", {"provider": "ollama", "language_hint": False})
    marked = record("private", "遇到了金色飞鸟。", route)
    with service.db.tx() as s:
        row = s.get(Record, marked["id"])
        assert initiative.eligible_owner_statement(s, row, set()) is None
        # A previously stored labelled turn may have no dedicated privacy flag.
        data = json.loads(row.payload)
        data.pop("private", None)
        row.payload = json.dumps(data, ensure_ascii=False)
    for include_calls in (False, True):
        context, refs = service.model_context("再说说这里", session_id=topic, include_calls=include_calls)
        assert "金色飞鸟" not in str(context) and marked["id"] not in refs
        assert "白鹭" in str(context) and ordinary["id"] in refs
    question = "青石桥观鸟还值得再去吗？"
    with service.db.sessions() as s:
        entry, ref, sources = prior_episode(s, service, {"session_id": "legacy"}, question, topical_anchors(question))
        assert ref == ordinary["id"] and "白鹭" in entry["quote"] and marked["id"] not in sources
        # Forgetting a preference does not delete the original chat.
        assert "金色飞鸟" in json.loads(s.get(Record, marked["id"]).payload)["reply"]


def test_actual_local_prompt_stops_using_forgotten_word(chat):
    client, say, topic, prompts = chat
    sid = topic()
    taught = say("以后我说茗茶阁，指的就是明茶阁", sid)
    assert taught["text"] == "管理语言习惯" and "明茶阁" not in str(taught)
    assert not prompts
    informed = say("聊聊茗茶阁的起源", sid)
    assert informed["model_route"]["language_hint"] is True
    assert "明茶阁" in json.dumps(prompts[-1], ensure_ascii=False)
    forgotten = say("忘掉茗茶阁这个纠正", sid)
    assert "忘" in forgotten["reply"]
    assert not client.get("/v2/cognition/language").json()["corrections"]
    for target in (sid, topic()):
        latest = say("聊聊茗茶阁的意思", target)
        assert "明茶阁" not in json.dumps(prompts[-1], ensure_ascii=False)
        assert informed["id"] not in latest["source_ids"]
