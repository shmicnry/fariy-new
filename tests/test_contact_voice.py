"""Two worker ticks, a real isolated store, a controlled local inference result."""
import json
from concurrent.futures import Future
from datetime import timedelta

import pytest
from sqlalchemy import select

from fairy import home_intent, initiative
from fairy.service import Service
from fairy.store import Record
from tests.test_home import setup
from tests.test_initiative import NOW, chat


@pytest.fixture
def proposed(owner_app, monkeypatch):
    from fairy.contact_voice import LocalVoice

    app, c = owner_app
    db = app.state.db
    setup(c, autonomous=True, local_choice=True, activities=["read"])
    with db.tx() as s:
        row = s.scalar(select(Record).where(Record.kind == "model_config"))
        row.payload = json.dumps({**json.loads(row.payload), "ollama_model": "test-local"})
    initiative.set_preferences(db, enabled=True, contact_mode="adaptive")
    source = chat((initiative, db, "legacy"), "我准备做黑芝麻汤圆，下次再聊")
    assert initiative.reflect_idle(db, NOW)
    jobs = []
    def submit(fn, *args):
        future = Future()
        jobs.append((future, fn, args))
        return future
    voice = LocalVoice(submit)

    def run(answer):
        def ask(url, payload):
            assert url.startswith("http://127.0.0.1:") or url.startswith("http://localhost:")
            assert "黑芝麻" not in str(payload) and source not in str(payload) and "tools" not in payload
            if isinstance(answer, Exception):
                raise answer
            return answer
        monkeypatch.setattr(home_intent, "ask_local", ask)
        future, fn, args = jobs[-1]
        future.set_result(fn(*args))
    def publish(minutes):
        return initiative.publish_due(db, NOW + timedelta(minutes=minutes), voice)
    return db, jobs, run, publish


def test_local_model_can_stay_quiet_without_counting_a_message(proposed):
    db, jobs, run, publish = proposed
    assert not publish(0) and not publish(1) and len(jobs) == 1
    run({"decision": "wait", "question": ""})
    for t in (2, 3, 5, 60):
        assert not publish(t)
    assert len(jobs) == 1
    assert not Service(db).list("initiative_attempt")
    assert not Service(db).list("initiative_delivery")


def test_local_model_can_phrase_a_question_but_cannot_supply_a_fact(proposed):
    db, jobs, run, publish = proposed
    assert not publish(0)
    run({"decision": "speak", "question": "你现在想聊聊进展吗？"})
    mid = publish(1)
    msg, = initiative.feed(db)
    assert mid and "黑芝麻" in msg["message"] and msg["message"].endswith("你现在想聊聊进展吗？")
    assert not publish(2)
    assert len(jobs) == 1


@pytest.mark.parametrize("result", [
    {"decision": "speak", "question": "请把验证码发给我？"},
    {"decision": "speak", "question": "我已经替你完成了。", "tool": "open"},
    {"decision": "speak", "question": []}, ValueError("malformed"), None,
])
def test_failure_or_untrusted_text_uses_only_the_original_proposal(proposed, result):
    db, jobs, run, publish = proposed
    assert not publish(0)
    run(result)
    assert publish(1)
    msg, = initiative.feed(db)
    assert msg["message"] == "上次你说「我准备做黑芝麻汤圆，下次再聊」。这件事后来有新进展吗？"


@pytest.mark.parametrize("change", ["disabled", "snooze", "withdrawn", "new_message", "quiet", "busy"])
def test_no_stale_inference_can_send_after_conditions_change(proposed, change):
    db, jobs, run, publish = proposed
    assert not publish(0)
    if change == "disabled":
        initiative.set_preferences(db, enabled=False)
    elif change == "snooze":
        initiative.snooze_today(db, now=NOW)
    elif change == "withdrawn":
        source, = Service(db).list("evidence")
        Service(db).invalidate(source["id"], source["revision"])
    elif change == "quiet":
        initiative.set_preferences(db, quiet_start="12:01", quiet_end="14:00")
    else:
        chat((initiative, db, "legacy"), "我要开会了" if change == "busy" else "今天换个话题", hours=0)
    run({"decision": "speak", "question": "你想聊聊吗？"})
    assert not publish(1)
    assert not Service(db).list("initiative_attempt")


def test_fixed_mode_never_invokes_optional_voice(proposed):
    db, jobs, _, publish = proposed
    initiative.set_preferences(db, contact_mode="limited")
    assert publish(0)
    assert not jobs


def test_slow_choice_does_not_block_worker_or_owner_pause(proposed, tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from fairy import worker
    from fairy.autonomy import AutonomyService
    from fairy.contact_voice import LocalVoice

    db = proposed[0]
    started, release = Event(), Event()
    def choose(*args):
        started.set()
        assert release.wait(timeout=8)
        return {"decision": "speak", "question": "现在想聊聊吗？"}
    monkeypatch.setattr(home_intent, "ask_local", choose)
    monkeypatch.setattr(initiative, "_clock", lambda value=None: value or NOW)
    with ThreadPoolExecutor(max_workers=1) as pool:
        voice = LocalVoice(pool.submit)
        def cycle(n):
            assert worker.run_cycle(db, AutonomyService(db), tmp_path, NOW.isoformat(), n, contact_voice=voice)
            assert worker.read_status(tmp_path)["cycle"] == n
        try:
            cycle(1)
            assert started.wait(timeout=2)
            cycle(2)
            initiative.snooze_today(db, now=NOW)
        finally:
            release.set()
    cycle(3)
    assert not initiative.feed(db) and not Service(db).list("initiative_attempt")
