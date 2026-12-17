"""Scope of speech repairs and adaptive end-of-utterance feedback. Synthetic data only."""
import asyncio
import json
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from fairy import language_dialogue as language, language_profile as profile
from fairy.store import Record
from tests.test_duplex import LOUD, SILENT
from tests.test_language_calls import session
from tests.test_language_profile import api, change, db
from tests.test_p1 import factory, local, post


def test_repair_is_a_spoken_candidate_until_explicitly_taught(factory):
    app, client = factory(lambda request: local("蓝色的风筝。"))
    db = app.state.db
    question = "蓝色风筝是什么意思"
    repair = language.interpret(db, "你听错了，我说的是红色风筝", previous=(float("inf"), question))
    assert "记住" in repair.reply
    pair = ("蓝色风筝", "红色风筝")
    assert language.interpret(db, question).hint == pair
    assert language.interpret(db, "我刚在公园放了蓝色风筝").hint is None
    result = post(client, "turns", {"text":question}, "typed").json()
    assert not result["model_route"].get("language_hint") and result["reply"] == "蓝色的风筝。"
    before, = profile.snapshot(db)["corrections"]
    assert before["usage"] == "speech"
    post(client, "turns", {"text":"以后我说蓝色风筝，指的是红色风筝"}, "teach")
    after, = profile.snapshot(db)["corrections"]
    assert after["usage"] == "alias" and after["id"] == before["id"]
    assert post(client, "turns", {"text":question}, "alias").json()["model_route"]["language_hint"]
    assert not post(client, "turns", {"text":"蓝色风征是什么意思"}, "typed_homophone").json()["model_route"].get("language_hint")
    assert language.interpret(db, "蓝色风征是什么意思").hint == ("蓝色风征", "红色风筝")


def test_confirmed_spoken_city_does_not_redirect_typed_place(db):
    reading = language.interpret(db, "衣春现在多少度")
    assert reading.clarify
    language.interpret(db, "我说的是宜春", pending=(float("inf"), ("今天", 1, True)), clarify=reading.clarify)
    assert language.interpret(db, "衣春现在多少度").city[0] == "宜春"
    assert not language.typed_place(db, "衣春现在多少度")
    language.interpret(db, "以后我说衣春，指的就是宜春")
    assert language.typed_place(db, "衣春现在多少度")[0] == "宜春"


def test_legacy_learning_is_read_only_until_assigned_scope(db, api):
    profile.teach(db, "旧影阁", "旧映阁", "general")
    with db.tx() as s:
        row = s.scalar(select(Record).filter_by(scope="language_private", kind="profile"))
        value = json.loads(row.payload)
        value["corrections"][0].pop("usage", None)
        row.payload = json.dumps(value)
    state = profile.snapshot(db)
    assert state["corrections"][0]["usage"] == "speech" and not language.active(state, spoken=False)
    assert language.interpret(db, "旧影阁是什么意思").hint == ("旧影阁", "旧映阁")
    updated = change(api, "teach", state["revision"], heard="旧影阁", correct="旧映阁", domain="general")
    assert updated["corrections"][0]["usage"] == "alias"
    assert language.active(updated, spoken=False)


def test_rare_speech_repair_loses_influence_and_sensitive_widening_needs_confirmation(db, api):
    language.interpret(db, "你听成旧影阁，我说的是旧映阁")
    state = profile.snapshot(db)
    item, = state["corrections"]
    assert item["usage"] == "speech"
    item["updated_at"] = (datetime.now(UTC) - timedelta(days=91)).isoformat()
    assert not language.active(state, spoken=True)
    voice = language.interpret(db, "你听成张瑜，我说的是张鱼")
    assert "确认" in voice.reply
    state = profile.snapshot(db)
    item = next(c for c in state["corrections"] if c["heard"] == "张瑜")
    confirmed = change(api, "confirm", state["revision"], id=item["id"])
    updated = change(api, "teach", confirmed["revision"], heard="张瑜", correct="张鱼", domain=item["domain"])
    proposed = next(c for c in updated["corrections"] if c["usage"] == "alias")
    assert proposed["status"] == "pending"
    restored = change(api, "forget", updated["revision"], id=proposed["id"])
    current = next(c for c in restored["corrections"] if c["id"] == item["id"])
    assert current["usage"] == "speech" and current["status"] == "active"


def test_gap_over_cutoff_can_be_learned_without_combining_partial_commands(owner_app):
    app, client = owner_app
    async def run():
        call, _, log = session(app)
        async def asr(_):
            return {"text":"接着说这本书", "provider":"local_whisper"}
        call._transcribe = asr
        try:
            await call.handle_audio(LOUD * 50 + SILENT * 40)
            await call.handle_audio(LOUD * 50 + SILENT * 50)
            await call.turn_task
            await call.turn_task
            stats = profile.snapshot(app.state.db)
            assert 800 < stats["endpoint_ms"] <= 1000
            assert stats["continuations"] == 1
            assert log.raw and all(text == "接着说这本书" for text, _ in log.raw)
        finally:
            call.close()
        next_call, _, _ = session(app)
        try:
            await next_call.handle_audio(SILENT)
            clip = LOUD * 50 + SILENT * 40 + LOUD * 50 + SILENT * 55
            assert sum(e["event"]=="speech_end" for e in next_call.vad.push(clip)) == 1
            short = next_call.vad.push(LOUD * 15 + SILENT * 30)
            assert short[-1]["event"] == "speech_end"
        finally:
            next_call.close()
    asyncio.run(run())


def test_interruption_feedback_is_local_bounded_and_resettable(owner_app):
    app, client = owner_app
    db = app.state.db
    async def run():
        call, _, log = session(app, camera=True)
        try:
            async def heard(_):
                return {"text":"我还没说完", "provider":"local_whisper"}
            call._transcribe = heard
            for _ in range(3):
                await call._process(LOUD * 45, dict(event="speech_end", voiced_ms=900, duration_ms=1500))
            state = profile.snapshot(db)
            assert state["continuations"] == 3 and 600 < state["endpoint_ms"] <= 1000
            assert not log.events and not log.raw and not log.words
            assert not state["corrections"]
            for _ in range(30):
                profile.observe(db, 9, 1500, None)
            assert profile.snapshot(db)["endpoint_ms"] < 600
            updated = change(client, "disable", state["revision"])
            await call._process(LOUD * 45, dict(event="speech_end", voiced_ms=900, duration_ms=1500))
            assert profile.snapshot(db) == updated and call.vad.endpoint_ms == 600
            reset = change(client, "reset_rhythm", updated["revision"])
            assert reset["continuations"] == reset["samples"] == 0
        finally:
            call.close()
    asyncio.run(run())


def test_feedback_rejects_partial_remote_and_quoted_claims(owner_app):
    app, _ = owner_app
    async def run():
        call, _, log = session(app)
        try:
            for fields in ({"partial":True}, {"provider":"remote"}, {"cloud_used":True}, {}):
                async def asr(_):
                    return {"text":"我还没说完" if fields else "她说我还没说完", **fields}
                call._transcribe = asr
                await call._process(LOUD * 45, dict(event="speech_end", voiced_ms=900, duration_ms=1500))
                if call.turn_task:
                    await call.turn_task
            assert not profile.snapshot(app.state.db)["continuations"]
            assert [text for text, _ in log.raw] == ["她说我还没说完"]
        finally:
            call.close()
    asyncio.run(run())


def test_gaps_after_short_commands_or_truncation_are_not_marked_as_continuations():
    from fairy.duplex import EnergyVad
    for first in (LOUD * 20, LOUD * 1500, LOUD * 50 + SILENT * 25):
        vad = EnergyVad()
        vad.push(first + SILENT * 40 + LOUD * 50)
        assert vad.continuation_ms is None
