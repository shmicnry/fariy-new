"""Handoff on one live PostgreSQL authority. Offline archives never elect a host."""
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
import hashlib
import json
import re
import secrets

from sqlalchemy import select, text, update

from . import desktop_control, embodiment, growth, home_consent, home_tasks
from .service import fail
from .store import Record, ScopeLock, now, view

_KEY = "72190519, hashtext(current_schema())"


@contextmanager
def serving(db):
    # Dedicated session. A running API/worker excludes even a maintenance handoff.
    with db.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        if not conn.scalar(text(f"SELECT pg_try_advisory_lock_shared({_KEY})")):
            fail(409, "handover_busy")
        try:
            with db.sessions() as s:
                embodiment.require_active(s)
            yield
        finally:
            conn.execute(text(f"SELECT pg_advisory_unlock_shared({_KEY})"))


@contextmanager
def _transition(db):
    # An isolated CLI is the sole writer permitted while host dispatch is frozen.
    with db.sessions.begin() as s:
        if not s.scalar(text(f"SELECT pg_try_advisory_xact_lock({_KEY})")):
            fail(409, "stop_api_and_worker")
        s.execute(update(ScopeLock).where(ScopeLock.id == "owner").values(version=ScopeLock.version + 1))
        row = embodiment.authority(s)
        if not row or row.status == "isolated" or view(row)["database"] != embodiment.database_id(s):
            fail(409, "live_authority_required")
        yield s, row
        row.revision += 1
        db.emit(s, "runtime", "host.changed", dict(epoch=view(row)["epoch"], status=row.status))


def status(db):
    with db.sessions() as s:
        row = embodiment.authority(s)
        if not row:
            return dict(state="unbound", here=embodiment.host_id())
        data = view(row)
        return dict(state=row.status, identity=data["identity"], epoch=data["epoch"], host=data["host"],
                    here=embodiment.host_id(), next_host=data.get("next_host"),
                    active=embodiment.matches(row), expires=data.get("expires"))


def prepare(db, target, epoch):
    with _transition(db) as (s, row):
        if (not embodiment.matches(row) or view(row)["epoch"] != epoch or
                target == embodiment.host_id() or not re.fullmatch("[0-9a-f]{64}", target)):
            fail(409, "host_changed")
        ticket = secrets.token_hex(32)
        row.status = "frozen"
        data = json.loads(row.payload)
        data.update(next_host=target, ticket_hash=hashlib.sha256(ticket.encode()).hexdigest(),
                    expires=(datetime.now(UTC)+timedelta(minutes=30)).isoformat())
        row.payload = json.dumps(data)
    return dict(status(db), ticket=ticket)


def reset_permissions(db, s):
    home_consent.fence(db, s)
    home_tasks.stop_tasks(db, s)
    growth.fence_restore(db, s)
    desktop_control.set_paused(db, s, True, desktop_control.state(s)[1])
    kinds = ("resource_peer","resource_lookup","resource_copy","resource_install","resource_skill",
             "home_preferences","device","skill_grant","skill_package","initiative_preferences","config",
             "vision_observation","duplex_work","home_study","home_life_goal","model_config")
    for row in s.scalars(select(Record).where(Record.scope=="owner",Record.kind.in_(kinds))):
        data = json.loads(row.payload)
        if row.status in ("deleted","revoked","invalidated","cancelled","rejected"):
            continue
        if row.kind in ("device","skill_grant","resource_peer"):
            row.status = "revoked"
            data.pop("token_hash",None)
        elif row.kind in ("resource_install","resource_skill"):
            row.status = "revoked"
        elif row.kind in ("home_preferences","initiative_preferences","skill_package"):
            data["enabled"] = False
            if row.kind == "skill_package":
                data["grant_ids"] = []
        elif row.kind == "config":
            data.update(mac_execute=False, mac_installed_apps=False, mac_file_write=False, mac_allowed_paths=[],mac_allowed_apps=[])
        elif row.kind == "model_config":
            data.pop("credential_ref", None)
            data.update(cloud_enabled=False, cloud_model="", cloud_base_url="", cloud_profiles=[])
            for route in data.get("task_routes", {}).values():
                route["cloud"] = "default"
        elif row.kind == "resource_lookup":
            row.status = "unknown" if row.status in ("unknown","running") else "revoked"
            data.update(title="", matches=[], lease=None)
        elif row.kind == "resource_copy" and row.status == "running":
            row.status = "unknown"
        elif row.kind == "vision_observation" and row.status == "pending":
            row.status = "discarded"
        elif row.kind == "duplex_work" and data.get("state") not in ("FAILED","CANCELLED","DELIVERED"):
            data.update(state="FAILED",error="host_changed")
        elif row.kind in ("home_study","home_life_goal") and row.status=="active":
            if row.kind == "home_study" and not data.get("enabled"):
                continue  # Disabled schedules still accept later withdrawal by ID.
            row.status = "paused"
        else:
            continue
        row.payload = json.dumps(data, ensure_ascii=False)
        row.revision += 1


def isolate(db,s):
    row = embodiment.authority(s)
    if row:
        row.status = "isolated"
        row.revision += 1
        data = json.loads(row.payload)
        for key in ("ticket_hash","expires","next_host"):
            data.pop(key,None)
        row.payload=json.dumps(data)


def _complete(db, ticket, rollback):
    with _transition(db) as (s,row):
        data = json.loads(row.payload)
        target = data["host"] if rollback else data.get("next_host")
        if (row.status != "frozen" or not target or target != embodiment.host_id()
                or not secrets.compare_digest(data["ticket_hash"],hashlib.sha256(ticket.encode()).hexdigest())
                or (not rollback and datetime.fromisoformat(data["expires"]) <= datetime.now(UTC))):
            fail(409, "invalid_handoff")
        if not rollback:
            reset_permissions(db,s)
        row.status = "active"
        row.payload = json.dumps(dict(identity=data["identity"], database=data["database"], host=target,
                                      epoch=data["epoch"]+1, changed_at=now(), previous_host=data["host"]))
    return status(db)


def accept(db, ticket):
    return _complete(db, ticket, False)


def abort(db, ticket):
    return _complete(db, ticket, True)
