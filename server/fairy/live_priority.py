"""A short, per-call heartbeat visible to sibling API and worker processes.

Only a random lease ID and heartbeat time are stored. No session, media, transcript,
device, participant or topic. An API crash must never indefinitely pause the worker.
"""
import asyncio
from datetime import UTC, datetime, timedelta
import logging

from sqlalchemy import delete, select, update
from sqlalchemy.exc import SQLAlchemyError
from fastapi import HTTPException

from .store import Record, uid

INTERVAL = 3
TTL = timedelta(seconds=12)
_KIND = (Record.scope == "runtime", Record.kind == "live_priority")
_LOG = logging.getLogger(__name__)


def clock():
    return datetime.now(UTC)


def busy(db):
    """Only defer optional work. Caller continues deadlines and worker status."""
    current = clock()
    with db.sessions() as s:
        return bool(s.scalar(select(Record.id).where(
            *_KIND, Record.created_at > (current - TTL).isoformat(),
            Record.created_at <= (current + TTL).isoformat()
        ).limit(1)))


def _touch(db, key, operation):
    # Heartbeats never take the owner write lock or wait for an in-flight model.
    try:
        with db.sessions.begin() as s:
            if guard := getattr(db, "guard_host", None):
                guard(s)
            now = clock()
            if operation == "start":
                s.execute(delete(Record).where(*_KIND, Record.created_at < (now - TTL * 5).isoformat()))
                s.add(Record(id=key, scope="runtime", kind="live_priority",
                             payload="{}", created_at=now.isoformat()))
            elif operation == "renew":
                # An update that races a close can never recreate a deleted lease.
                s.execute(update(Record).where(*_KIND, Record.id == key).values(created_at=now.isoformat()))
            else:
                s.execute(delete(Record).where(*_KIND, Record.id == key))
    except (SQLAlchemyError, HTTPException) as exc:
        _LOG.warning("Live priority heartbeat unavailable: %s", type(exc).__name__)


async def _maintain(db, key, session):
    while not session.closed:
        await asyncio.sleep(INTERVAL)
        if not session.closed:
            await asyncio.to_thread(_touch, db, key, "renew")


def start(db, session):
    if session.closed or getattr(session, "_live_priority", None):
        return
    key = uid()
    _touch(db, key, "start")
    session._live_priority = (db, key, asyncio.create_task(_maintain(db, key, session)))


def stop(session):
    item = getattr(session, "_live_priority", None)
    if item:
        db, key, heartbeat = item
        session._live_priority = None
        if not heartbeat.done():
            heartbeat.cancel()
        _touch(db, key, "close")
