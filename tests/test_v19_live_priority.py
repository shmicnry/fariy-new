"""Process-independent, short-lived priority without storing call contents."""
import asyncio
from datetime import timedelta
from types import SimpleNamespace

from fairy import live_priority, worker
from fairy.store import Store, Record, now, view


def test_overlapping_calls_and_abandoned_lease(owner_app, monkeypatch):
    app, _ = owner_app
    db = app.state.db
    worker_db = Store(db.engine.url)

    async def scenario():
        first = SimpleNamespace(session_id="private", closed=False)
        second = SimpleNamespace(session_id="private", closed=False)
        assert not live_priority.busy(worker_db)
        live_priority.start(db, first)
        live_priority.start(db, first)
        live_priority.start(db, second)
        try:
            with worker_db.sessions() as s:
                rows = s.query(Record).filter_by(kind="live_priority").all()
                assert len(rows) == 2
                assert "private" not in str([view(row) for row in rows])
                assert all(row.scope == "runtime" for row in rows)
            assert live_priority.busy(worker_db)
            live_priority.stop(first)
            live_priority.stop(first)
            assert live_priority.busy(worker_db)
            clock = live_priority.clock()
            monkeypatch.setattr(live_priority, "clock", lambda: clock + timedelta(seconds=45))
            assert not live_priority.busy(worker_db)
        finally:
            live_priority.stop(second)
    asyncio.run(scenario())
    worker_db.engine.dispose()


def test_priority_renews_and_releases_and_background_yields_without_skipping_deadlines(
        owner_app, tmp_path, monkeypatch):
    app, _ = owner_app
    db = app.state.db
    seen = []
    monkeypatch.setattr(worker, "home_cycle", lambda *a, **kw: seen.append("home") or True)
    monkeypatch.setattr(worker, "tick", lambda db: seen.append("tick") or True)
    monkeypatch.setattr(worker, "refresh_due_source", lambda *a: seen.append("source"))
    monkeypatch.setattr(live_priority, "INTERVAL", .05)
    clock = live_priority.clock()
    monkeypatch.setattr(live_priority, "clock", lambda: clock)
    with db.tx() as s:
        db.add(s, "owner", "card", {"subtype": "reminder", "remind_at": now()})

    async def scenario():
        call = SimpleNamespace(closed=False)
        live_priority.start(db, call)
        try:
            monkeypatch.setattr(live_priority, "clock", lambda: clock + timedelta(seconds=7))
            await asyncio.sleep(.2)
            monkeypatch.setattr(live_priority, "clock", lambda: clock + timedelta(seconds=15))
            assert live_priority.busy(db)
            assert worker.background_cycle(db, tmp_path)
            autonomy = SimpleNamespace(enforce_budget=lambda: [], refresh=lambda: seen.append("autonomy") or [])
            assert worker.run_cycle(db, autonomy, tmp_path, now(), 1, check_initiative=False)
            assert not seen
            assert worker.read_status(tmp_path)["reminders_dispatched"] == 1
        finally:
            live_priority.stop(call)
        assert not live_priority.busy(db)
        assert worker.background_cycle(db, tmp_path)
        assert seen == ["home"]
    asyncio.run(scenario())


def test_mobile_owner_call_updates_worker_priority(owner_app):
    app, client = owner_app
    sid = client.post("/v2/sessions", json={"title": "live"}).raise_for_status().json()["session_id"]
    path = "/v2/duplex/mobile"
    call = client.post(path, json={"session_id": sid, "call_mode": "video"}).raise_for_status().json()
    try:
        assert live_priority.busy(app.state.db)
    finally:
        client.delete(path + "/" + call["session_id"]).raise_for_status()
    assert not live_priority.busy(app.state.db)
