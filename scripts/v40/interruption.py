"""Faults at different boundaries of a durable job. Synthetic events only."""
from datetime import UTC, datetime, timedelta
import json
import os
import secrets
import subprocess
import sys
from uuid import uuid4

from sqlalchemy import select

from fairy.store import Store, Event
from fairy.workbench import Queue, KIND
from tests.db import postgres_url, cleanup_schemas


def child(url, stage):
    db = Store(url)
    q = Queue(db)
    task = q.take("measure")
    if stage != "claim":
        assert q.note(task, "read")
    if stage in ("uncommitted", "committed"):
        assert q.note(task, "verify")
        if stage == "uncommitted":
            original = db.emit
            def crash(*args, **kw):
                original(*args, **kw)
                os._exit(19)
            db.emit = crash
        assert q.finish(task, "done", task["goal"])
    os._exit(19)


def trial(stage):
    url = postgres_url()
    db = Store(url)
    q = Queue(db)
    with db.tx() as s:
        for i in range(3):
            db.add(s, "owner", KIND, dict(goal=str(uuid4()), tool="measure", resource="local",
                   attempts=0, due=datetime.now(UTC).isoformat(),deliver=True), "queued")
    jobs = sorted(q.items(), key=lambda j:j["due"])
    assert subprocess.run([sys.executable, __file__, url, stage]).returncode == 19
    before = {j["id"]:j for j in q.items()}[jobs[0]["id"]]
    assert before['status'] == ("done" if stage == "committed" else "running")
    assert not q.take("measure", busy=True)
    q.transition(jobs[1]["id"],1,"cancel")
    q.recover(datetime.now(UTC)+timedelta(minutes=3))
    assert not q.finish(before, "done", "late")
    while job := q.take("measure"):
        assert q.finish(job,"done",job["goal"])
        assert not q.finish(job,"done","duplicate")
    final = q.items()
    assert sum(j["status"]=="cancelled" for j in final)==1
    assert all(j["result"]==j["goal"] for j in final if j["status"]=="done")
    with db.sessions() as s:
        events = [json.loads(e.payload)["id"] for e in s.scalars(select(Event).filter_by(type="agent.delivered"))]
    assert sorted(events)==sorted([jobs[0]["id"],jobs[2]["id"]])
    db.engine.dispose()


if __name__ == "__main__":
    if len(sys.argv)>1:
        child(*sys.argv[1:])
    stages = ["claim", "reading","uncommitted","committed"]*2 + ["uncommitted","committed"]
    secrets.SystemRandom().shuffle(stages)
    try:
        for i, stage in enumerate(stages):
            trial(stage)
            print(i+1,stage,"PASS",flush=True)
    finally:
        cleanup_schemas()
