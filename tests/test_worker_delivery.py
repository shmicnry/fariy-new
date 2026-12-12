import json
from datetime import datetime, timedelta, timezone

import pytest

from fairy import initiative, initiative_push as push, worker
from fairy.store import Record, Store, now
from tests.db import postgres_url


@pytest.fixture
def db(tmp_path):
    return Store(postgres_url(tmp_path))


def enqueue(db, age=1):
    with db.tx() as s:
        row = db.add(s, "owner", "initiative_delivery",
                     {"turn_id": "turn", "session_id": "session"}, "queued")
        row.created_at = (datetime.now(timezone.utc) - timedelta(minutes=age)).isoformat()
        return row.id


def test_outbox_retry_and_completion(db, monkeypatch):
    for name in ("a", "b"):
        push.register(db, name, "sandbox", name * 64)
        with db.tx() as s:
            s.get(Record, push._id(name)).created_at = "2020-01-01T00:00:00+00:00"
    rid = enqueue(db)
    monkeypatch.setenv("FAIRY_APNS_CERT_FILE", __file__)
    monkeypatch.setattr(initiative, "deliverable", lambda *a, **kw: True)
    results = iter(["retry", "sent", "invalid"])
    monkeypatch.setattr(push, "_send", lambda *a: next(results))
    push.deliver_pending(db)
    push.deliver_pending(db)
    push.deliver_pending(db)  # Still backing off on the first device.
    with db.tx() as s:
        row = s.get(Record, rid)
        assert row.status == "queued"
        data = json.loads(row.payload)
        for receipt in data["attempts"].values():
            receipt["after"] = ""
        row.payload = json.dumps(data)
    push.deliver_pending(db)
    push.deliver_pending(db)
    with db.tx() as s:
        row = s.get(Record, rid)
        assert row.status == "completed"
        receipts = json.loads(row.payload)["attempts"].values()
        assert sorted((r["count"], r["result"]) for r in receipts) == [(1, "sent"), (2, "invalid")]
        assert len(push._installations(s)) == 1


def test_outbox_expiry_without_cert_and_no_targets(db, monkeypatch):
    old, fresh = enqueue(db, 31), enqueue(db)
    monkeypatch.delenv("FAIRY_APNS_CERT_FILE", raising=False)
    push.deliver_pending(db)
    with db.tx() as s:
        assert s.get(Record, old).status == "expired"
        assert s.get(Record, fresh).status == "queued"
    assert push._claim(db, datetime.now(timezone.utc)) is None
    with db.tx() as s:
        assert s.get(Record, fresh).status == "skipped"


def test_worker_failure_preserves_due_reminder(db, tmp_path, monkeypatch):
    def fail(*args):
        raise RuntimeError("private detail")

    with db.tx() as s:
        db.add(s, "owner", "card", {"subtype": "reminder", "remind_at": now()})
    monkeypatch.setattr(worker, "recover_stale_invocations", fail)
    assert not worker.run_cycle(db, None, tmp_path, now(), 1, check_initiative=False)
    status = worker.read_status(tmp_path)
    assert status["reminders_dispatched"] == 1
    assert status["background_error"] == "RuntimeError"
    assert "private detail" not in str(status)
    assert worker.dispatch_due_reminders(db) == []

def test_push_can_skip_twenty_backing_off_targets(db, monkeypatch):
    push.register(db, "mac", "sandbox", "f"*64)
    with db.tx() as s:
        device, = push._installations(s)
        device.created_at = "2020-01-01T00:00:00+00:00"
        for _ in range(20):
            row = db.add(s,"owner","initiative_delivery",
                         {"turn_id":"early","session_id":"test",
                          "attempts":{device.id:{"after":"2099-01-01T00:00:00+00:00"}}},"queued")
            row.created_at = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    target = enqueue(db)
    monkeypatch.setattr(initiative, "deliverable", lambda *a, **kw: True)
    claim = push._claim(db, datetime.now(timezone.utc))
    assert claim and claim[0] == target
