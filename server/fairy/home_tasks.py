"""One durable, revision-fenced step at a time for owner-requested home tasks."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select, text

from . import desktop_control, home_consent, home_library
from .home import _change, check_enabled, host_active
from .home_desktop import desktop_idle
from .home_policy import Action, Activity
from .home_spaces import Space, policy, require_tool
from .service import fail
from .store import Event, Record, Request, uid, view

Operation = Literal["approve", "pause", "resume", "recheck", "cancel"]
LEASE = timedelta(minutes=10)
TERMINAL = {"completed", "cancelled"}
PUBLIC = (
    "id",
    "kind",
    "space",
    "revision",
    "status",
    "created_at",
    "due_at",
    "activity",
    "action",
    "knowledge_id",
    "attempts",
    "checkpoint",
    "code",
    "result_id",
)


class HomeTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["activity", "learn", "explore"]
    space: Space = "life"
    due_at: AwareDatetime | None = None
    knowledge_id: UUID | None = None
    activity: Activity | None = None
    action: str = Field("start", max_length=20)
    source: str = Field("", pattern=r"^(?:[0-9a-f]{64})?$")
    application: str = Field("", max_length=90, pattern=r"^(?:\w[\w -]*(?:\.[\w-]+)*)?$")
    control: str = Field("", pattern=r"^(?:AC|[0-9+×÷.=-])?$")
    url: str = Field("", max_length=180)

    @model_validator(mode="after")
    def compatible(self):
        if self.kind != "learn" and self.space != "life":
            raise ValueError("life_activity_required")
        if (self.kind == "learn") != bool(self.knowledge_id):
            raise ValueError("invalid_task_source")
        if self.url and (
            self.kind != "explore"
            or self.activity not in (None, "douyin")
            or not re.fullmatch(
                r"https://(?:www\.douyin\.com/(?:video|note)/[0-9]{1,32}|"
                r"v\.douyin\.com/[A-Za-z0-9_-]{1,64})/?",
                self.url,
            )
        ):
            raise ValueError("public_douyin_url_required")
        if self.kind == "activity":
            action = _action(self.model_dump())
            if action.action == "browse" or action.action != self.action or action.application != self.application:
                raise ValueError("noncanonical_action")
        elif self.action != "start" or self.application or self.control or self.source:
            raise ValueError("unexpected_task_action")
        elif self.activity and (
            self.kind != "explore" or self.activity not in ("read", "music", "video", "douyin")
        ):
            raise ValueError("invalid_exploration")
        return self


class HomeTaskRevision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)


def _action(task):
    return Action(**{k: task[k] for k in ("activity", "action", "source", "application", "control")})


def _tasks():
    return select(Record).where(Record.scope == "owner", Record.kind == "home_task")


def busy(s, current=None):
    """Autonomous work must yield to any live task lease."""
    clock = current or datetime.now(UTC)
    return any(
        datetime.fromisoformat(view(row)["lease_until"]) > clock
        for row in s.scalars(_tasks().where(Record.status == "running"))
    )


def goal_observed_at(s, task, now):
    """A later authorized foreground sample is evidence for an open goal only, not a receipt."""
    if (task["status"] != "unknown" or not task.get("desktop") or task.get("action") != "open"
            or task.get("activity") not in ("desktop", "game") or not task.get("application")
            or task.get("desktop_steps") or task.get("source") or not task.get("attempted_at")):
        return
    from .home import _rows
    from .initiative import DATA

    last = s.scalar(_rows("home_activity").where(DATA["desktop_revision"].astext.is_not(None)).limit(1))
    if not last or last.status != "completed":
        return
    proof = view(last)
    if (proof.get("action") != "observe" or proof.get("verification") != "foreground_observed"
            or proof.get("autonomous") is not False or proof.get("desktop_labels")
            or proof.get("application") != task["application"] or proof.get("desktop_stop")
            or proof.get("desktop_topic") != task.get("desktop_topic")
            or proof["desktop_revision"] != task.get("desktop_revision")
            or desktop_control.state(s) != (False, proof["desktop_revision"])):
        return
    try:
        start = datetime.fromisoformat(proof["desktop_started_at"])
        if (datetime.fromisoformat(task["attempted_at"]) < start <= datetime.fromisoformat(proof["finished_at"]) <= now
                and now - start <= timedelta(seconds=30) and _policy(s, task) == task["policy_revision"]):
            return proof["finished_at"]
    except (KeyError, TypeError, ValueError, HTTPException):
        return


def _public(session, row):
    task = view(row)
    result = {k: task.get(k) for k in PUBLIC}
    if task.get("practice"):
        result.update(action="practice", desktop_plan=True)
    if task.get("desktop_steps"):
        result["desktop_plan"] = True
    if observed := goal_observed_at(session, task, datetime.now(UTC)):
        result["goal_observed_at"] = observed
    for field in ("knowledge_id", "result_id"):
        if task.get(field):
            status = session.scalar(
                select(Record.status).where(
                    Record.scope == "owner",
                    Record.id == task[field],
                )
            )
            if status not in ("active", "completed"):
                result[field] = None
                result["code"] = "source_revoked"
    return result


def _event(db, session, row, event):
    from .home_requests import sync_task

    task = view(row)
    db.emit(
        session,
        "owner",
        "home.task_changed",
        {
            "id": row.id,
            "event": event,
            "revision": row.revision,
            "status": row.status,
            "checkpoint": task["checkpoint"],
            "code": task["code"],
        },
    )
    if row.status in ("blocked", "unknown"):
        home_consent.suspend_if_unsafe(db, session, task)
    sync_task(db, session, row)


def _transition(db, s, row, event, status, *, code="", **changes):
    _change(row, status, code=code, **changes)
    _event(db, s, row, event)
    return _public(s, row)


def _policy(s, task):
    prefs = check_enabled(s)
    if task["kind"] == "learn":
        home_library.require_source(s, task["knowledge_id"], task["space"])
        require_tool(s, task["space"], "learn")
    elif task["kind"] == "explore":
        require_tool(s, "life", "import")
        require_tool(s, "life", "learn")
        if not prefs.autonomous or not prefs.auto_learn:
            fail(403, "exploration_disabled")
        activity = "douyin" if task["url"] else task["activity"]
        if activity and activity not in prefs.activities:
            fail(403, "home_activity_denied")
    elif task["kind"] == "activity":
        if task["desktop"]:
            desktop_control.require_available(s)
        if practice := task.get("practice"):
            from .mac_bridge import launch_identity
            if practice.get("pair") or practice.get("role"):
                from .desktop_workflow import resolve
                resolve(s, practice.get("pair") or [practice])
            elif launch_identity(task["application"]) != practice["identity"]:
                fail(409, "home_preferences_changed")
        if any(step["activity"] not in prefs.activities for step in task.get("desktop_steps", [])):
            fail(403, "home_activity_denied")
        if task["activity"] == "read" and task["action"] == "start":
            require_tool(s, "life", "import")
        if task["activity"] not in prefs.activities or (task["desktop"] and not prefs.desktop_enabled):
            fail(403, "home_activity_denied")
    return _policy_revision(s, prefs, task["space"], include_config=task["desktop"] or bool(task["url"]))


def _policy_revision(s, prefs, space, *, include_config):
    config = None
    if include_config:
        config = s.scalar(
            select(Record.revision).where(
                Record.scope == "owner",
                Record.kind == "config",
                Record.status == "active",
            )
        )
    return [prefs.revision, policy(s, space)["revision"], config]


def _create(db, s, body, *, allow_grant=True, desktop_steps=None, desktop_topic=None, installed_target=None, practice=None):
    data = body.model_dump(mode="json")
    due = (body.due_at or datetime.now(UTC)).astimezone(UTC)
    desktop = body.kind == "activity" and _action(data).requires_desktop()
    data.update(
        due_at=due.isoformat(timespec="microseconds"),
        desktop=desktop,
        attempts=0,
        checkpoint=0,
        interruptions=0,
        approved=False,
        code="",
    )
    if desktop_topic and desktop:
        data["desktop_topic"] = desktop_topic
    if desktop_steps:
        data["desktop_steps"] = desktop_steps
    if practice:
        data["practice"] = practice
    data["policy_revision"] = _policy(s, data)
    status = "awaiting_approval" if desktop or body.url else "queued"
    if status == "awaiting_approval" and (scope := home_consent.routine(s, data)):
        grant, identity = scope
        data.update(approved=True, routine_apps=True, grant_id=grant.id, installed_target=identity)
        status = "queued"
    elif allow_grant and status == "awaiting_approval" and (grant := home_consent.lookup(s, data)):
        data.update(approved=True, grant_id=grant.id)
        status = "queued"
    if installed_target and allow_grant and desktop_topic and not desktop_steps and (
            body.activity, body.action, body.source, body.control) == ("desktop", "open", "", ""):
        data.update(approved=True, installed_target=installed_target)
        status = "queued"
    row = db.add(s, "owner", "home_task", data, status)
    _event(db, s, row, "enqueue")
    return _public(s, row)


def enqueue_learning(db, s, knowledge_id, space):
    """The caller already holds db.tx(). Repeated discovery reuses this exact source version."""
    check_enabled(s)
    require_tool(s, space, "learn")
    home_library.require_source(s, knowledge_id, space)
    row = s.scalar(
        _tasks()
        .where(
            text("payload::jsonb->>'knowledge_id'=:kid AND payload::jsonb->>'space'=:space").bindparams(
                kid=knowledge_id, space=space
            ),
        )
        .order_by(Record.created_at.desc())
        .limit(1)
    )
    if row:
        return _public(s, row)
    return _create(db, s, HomeTaskInput(kind="learn", knowledge_id=knowledge_id, space=space))


def enqueue(home, body, key):
    request = {"op": "home.task.enqueue", "task": body.model_dump(mode="json")}
    with home.db.tx() as s:
        check_enabled(s)
        replay = home.replay(s, key, request)
        if replay:
            return _public(s, home.get(s, replay["id"], "home_task"))
        result = _create(home.db, s, body)
        home.remember_result(s, key, request, {"id": result["id"]})
        return result


def ensure_running(s, task):
    """Called under the owner lock before committing the result of work outside it."""
    row = s.get(Record, task["id"], populate_existing=True)
    if (
        not row
        or row.scope != "owner"
        or row.kind != "home_task"
        or row.status != "running"
        or row.revision != task["revision"]
    ):
        fail(409, "task_interrupted")
    current = view(row)
    if current["desktop"]:
        desktop_control.require_available(s, current.get("desktop_revision", 0))
    if datetime.fromisoformat(current["lease_until"]) <= datetime.now(UTC):
        fail(409, "task_lease_expired")
    if _policy(s, current) != current["policy_revision"]:
        fail(409, "home_preferences_changed")
    home_consent.require_current(s, current)
    if current.get("practice", {}).get("lesson"):
        from .skill_growth import require_current
        require_current(s, current)
    if not current.get("routine_apps") and (expected := current.get("installed_target")):
        from .mac_bridge import launch_identity
        if launch_identity(current["application"]) != expected:
            fail(409, "home_preferences_changed")
    return row


def complete_step(db, s, task, *, result_id, checkpoint):
    """Close the task in the same owner transaction that publishes its result."""
    row = ensure_running(s, task)
    _transition(
        db,
        s,
        row,
        "completed",
        "completed",
        result_id=result_id,
        checkpoint=checkpoint,
        approved=False,
        interruptions=0,
    )


def _receipt(s, task):
    """Read an existing dispatch receipt without ever issuing a second desktop command."""
    if task["kind"] != "activity" or not task.get("dispatch_key"):
        return None
    receipt = s.scalar(
        select(Request).where(
            Request.scope == "owner",
            Request.key == task["dispatch_key"],
        )
    )
    if receipt:
        row = s.get(Record, json.loads(receipt.result)["id"])
        if row and row.scope == "owner" and row.kind == "home_activity":
            return row
    return None


def _recover(db, s, row):
    task = view(row)
    receipt = _receipt(s, task)
    if receipt and receipt.status == "completed":
        return _transition(db, s, row, "recovered", "completed", result_id=receipt.id, checkpoint=1)
    if receipt and receipt.status == "cancelled" and view(receipt).get("verification") == "desktop_interrupted":
        return _transition(db, s, row, "cancel", "cancelled", approved=False, code="desktop_interrupted")
    if (task["desktop"] and not receipt and row.status == "running"
            and desktop_control.state(s) != (False, task.get("desktop_revision", 0))):
        # A handoff won the race before the first dispatch. No effect to reconcile.
        return _transition(db, s, row, "pause", "paused", approved=False, grant_id=None, code="desktop_paused")
    if task["desktop"] or row.status == "unknown":
        return _transition(db, s, row, "recheck", "unknown", code="outcome_unknown")
    count = task["interruptions"] + 1
    return _transition(
        db,
        s,
        row,
        "interrupted",
        "queued" if count < 3 else "failed",
        interruptions=count,
        code="task_interrupted",
    )


def stop_tasks(db, s):
    """Fence unfinished work in the same owner transaction as the home stop."""
    for row in s.scalars(_tasks().where(Record.status.in_(("running", "queued", "awaiting_approval")))):
        task = view(row)
        if row.status == "running":
            receipt = _receipt(s, task)
            if receipt and receipt.status == "running":
                _change(receipt, "cancelled")
            if task["desktop"] or receipt and receipt.status == "completed":
                _recover(db, s, row)
                continue
        _transition(db, s, row, "stop", "paused", approved=False, code="home_stopped")


def multi_step(task):
    """A single-step recheck cannot safely resume a partially executed plan."""
    return bool(task.get("desktop_steps") or (task.get("practice") or {}).get("pair"))


def _recheck(db, s, row, op, *, require_same_policy=False):
    task = view(row)
    if task.get("practice", {}).get("lesson") or (multi_step(task) and task["attempts"]):
        fail(409, "task_transition_denied")
    policy = _policy(s, task)
    if require_same_policy and policy != task["policy_revision"]:
        fail(409, "home_preferences_changed")
    status = "awaiting_approval" if task["desktop"] or task["url"] else "queued"
    return _transition(
        db, s, row, op, status, approved=False, grant_id=None, routine_apps=False, policy_revision=policy, interruptions=0
    )


def requeue(db, s, row):
    """No new authority or retries of uncertain effects. Preserve only a live routine grant."""
    if (
        row is None
        or row not in s
        or row.scope != "owner"
        or row.kind != "home_task"
        or row.status != "blocked"
        or view(row)["code"] == "outcome_unknown"
    ):
        fail(409, "task_transition_denied")
    task = view(row)
    if task.get("practice", {}).get("lesson"):
        fail(409, "task_transition_denied")
    if (task.get("routine_apps") and task.get("grant_id") and task.get("practice")
            and task["code"] in {"login_required", "verification_required", "registration_required",
                                 "accessibility_permission_required", "screen_recording_permission_required"}):
        if _policy(s, task) != task["policy_revision"]:
            fail(409, "home_preferences_changed")
        home_consent.require_current(s, task)
        return _transition(db, s, row, "recheck", "queued", approved=True, interruptions=0)
    return _recheck(db, s, row, "recheck", require_same_policy=True)


def _control(home, rid, op, revision):
    with home.db.tx() as s:
        check_enabled(s)
        row = home.get(s, rid, "home_task")
        task = view(row)
        if row.revision != revision:
            fail(409, "revision_conflict")
        if row.status in TERMINAL:
            fail(409, "task_closed")
        can_pause = row.status == "queued" or row.status == "running" and not task["desktop"]
        if op == "cancel" or op == "pause" and can_pause:
            receipt = _receipt(s, task)
            if receipt and receipt.status == "completed":
                return _recover(home.db, s, row)
            if receipt and receipt.status == "running":
                if task["desktop"]:
                    request_stop(home.db, s, receipt)
                    return _public(s, row)
                _change(receipt, "cancelled")
            return _transition(
                home.db, s, row, op, "paused" if op == "pause" else "cancelled", approved=False
            )
        if op == "recheck" and row.status == "unknown":
            return _recover(home.db, s, row)
        if op == "approve":
            from .home_requests import require_current_approval

            if task.get("desktop_steps") or task.get("practice"):
                # Legacy task clients display only a single action. Require the full plan card.
                fail(409, "desktop_plan_approval_required")
            require_current_approval(s, row)
            home_consent.decide(home.db, s, row, "allow_once")
            return _public(s, row)
        if row.status not in {
            "resume": {"paused"},
            "recheck": {"blocked", "failed", "awaiting_approval"},
        }.get(op, set()):
            fail(409, "task_transition_denied")
        return _recheck(home.db, s, row, op)


def request_stop(db, s, receipt):
    # Keep the worker slot reserved through the last native result.
    if not view(receipt).get("desktop_stop"):
        _change(receipt, "running", desktop_stop=True)
        db.emit(s, "owner", "home.desktop_stop_requested", {"id": receipt.id})


def _step(home, task):
    if task["kind"] != "activity":
        from .home_learning import step

        return step(home, task)
    if task["desktop"] and not desktop_idle():
        fail(409, "desktop_busy")
    # Revalidate inside the same transaction that creates the activity receipt.
    options = {"desktop_steps": task["desktop_steps"]} if task.get("desktop_steps") else {}
    if task.get("practice"):
        options["practice"] = task["practice"]
    receipt = home.run(_action(task), key=task["dispatch_key"], guard=lambda s: ensure_running(s, task), **options)
    if receipt["status"] == "completed":
        return {"status": "completed", "checkpoint": 1, "result_id": receipt["id"]}
    if receipt["status"] == "cancelled" and receipt.get("verification") == "desktop_interrupted":
        return {"status": "cancelled", "code": "desktop_interrupted"}
    status = "blocked" if receipt["status"] == "blocked" else "unknown"
    return {"status": status, "code": receipt.get("verification", "outcome_unknown")}


def _code(value):
    return (
        value if isinstance(value, str) and re.fullmatch("[a-z][a-z_]{0,63}", value) else "step_failed"
    )


def _invalid(db, s, row, exc):
    if view(row)["kind"] == "learn" and exc.detail in ("knowledge_not_found", "source_revoked"):
        return _transition(db, s, row, "withdrawn", "cancelled", code="source_revoked")
    return _transition(db, s, row, "blocked", "blocked", code=_code(exc.detail))


def tick(home, current=None, *, idle_lesson=False):
    """Claim a single due step, release the writer lock during work, then fence its receipt."""
    clock = (current or datetime.now(UTC)).astimezone(UTC)
    db = home.db
    with db.tx() as s:
        if not host_active(s):
            return None
        running = s.scalar(_tasks().where(Record.status == "running").limit(1))
        if running:
            if datetime.fromisoformat(view(running)["lease_until"]) > clock:
                return None
            return _recover(db, s, running)
        due = text("payload::jsonb->>'due_at' <= :clock").bindparams(
            clock=clock.isoformat(timespec="microseconds")
        )
        row = s.scalar(
            _tasks()
            .where(Record.status == "queued", due)
            .order_by(
                text("payload::jsonb->>'due_at'"),
                Record.created_at,
                Record.id,
            )
            .limit(1)
        )
        if idle_lesson and not row:
            from .skill_growth import offer
            row = offer(home, s, clock)
        if not row:
            return None
        task = view(row)
        try:
            if _policy(s, task) != task["policy_revision"]:
                fail(409, "home_preferences_changed")
            home_consent.require_current(s, task)
        except HTTPException as exc:
            return _invalid(db, s, row, exc)
        if (task["desktop"] or task["url"]) and not task["approved"]:
            return _transition(db, s, row, "approval", "awaiting_approval")
        _change(
            row,
            "running",
            attempts=task["attempts"] + 1,
            attempted_at=datetime.now(UTC).isoformat() if task["desktop"] else None,
            desktop_revision=desktop_control.require_available(s) if task["desktop"] else None,
            code="",
            lease_until=(max(clock, datetime.now(UTC)) + LEASE).isoformat(),
            dispatch_key="home-task:" + uid(),
        )
        _event(db, s, row, "start")
        task = view(row)
    try:
        result = _step(home, task)
    except HTTPException as exc:
        uncertain = task["desktop"] and exc.detail in (
            "outcome_unknown",
            "mac_home_timeout",
            "mac_home_invalid_output",
            "mac_home_action_failed",
        )
        result = {"status": "unknown" if uncertain else "blocked", "code": exc.detail}
    except Exception:  # noqa: BLE001 - A native command may already have taken effect.
        result = {"status": "unknown" if task["desktop"] else "failed", "code": "step_failed"}
    with db.tx() as s:
        row = home.get(s, task["id"], "home_task")
        if row.status != "running" or row.revision != task["revision"]:
            return _public(s, row)
        try:
            ensure_running(s, task)
        except HTTPException as exc:
            # Revocation can win the dispatch guard before HomeService even reserves a receipt.
            if exc.detail == "consent_revoked" and _receipt(s, task) is None:
                return _invalid(db, s, row, exc)
            if task["desktop"]:
                return _recover(db, s, row)
            return _invalid(db, s, row, exc)
        if not isinstance(result, dict):
            result = {}
        status = result.get("status")
        if task["desktop"] and status == "cancelled":
            return _recover(db, s, row)

        def invalid_step():
            status = "unknown" if task["desktop"] else "failed"
            return _transition(db, s, row, "failed", status, code="invalid_step_result")

        checkpoint = result.get("checkpoint", task["checkpoint"])
        if (
            status not in ("queued", "completed", "blocked", "unknown", "failed", "awaiting_approval")
            or type(checkpoint) is not int
            or checkpoint < task["checkpoint"]
            or (status == "queued" and checkpoint == task["checkpoint"])
        ):
            return invalid_step()
        changes = {"checkpoint": checkpoint, "interruptions": 0}
        if status == "queued":
            changes["due_at"] = clock.isoformat(timespec="microseconds")
        if result.get("result_id"):
            try:
                changes["result_id"] = str(UUID(str(result["result_id"])))
            except ValueError:
                return invalid_step()
        if status != "queued":
            changes["approved"] = False
        return _transition(
            db,
            s,
            row,
            "checkpoint" if status == "queued" else status,
            status,
            code=_code(result["code"]) if result.get("code") else "",
            **changes,
        )


def home_task_routes(home, owner, key):
    def private(response: Response):
        response.headers["Cache-Control"] = "private, no-store"

    router = APIRouter(prefix="/home/tasks", dependencies=[Depends(owner), Depends(private)])
    task_key = Depends(key)

    @router.post("")
    def create(body: HomeTaskInput, k=task_key):
        return enqueue(home, body, k)

    @router.get("")
    def listing(space: Space | None = None):
        with home.db.sessions() as s:
            check_enabled(s)
            query = _tasks()
            if space:
                query = query.where(text("payload::jsonb->>'space'=:space").bindparams(space=space))
            rows = s.scalars(query.order_by(Record.created_at.desc(), Record.id.desc()).limit(100))
            return {"tasks": [_public(s, row) for row in rows]}

    @router.get("/{rid}")
    def detail(rid: str):
        with home.db.sessions() as s:
            check_enabled(s)
            row = home.get(s, rid, "home_task")
            task = _public(s, row)
            if row.status == "awaiting_approval":
                data = view(row)
                task["approval"] = {
                    k: data[k]
                    for k in ("application", "action", "activity", "source", "control", "url")
                }
                if data.get("desktop_steps") or data.get("practice"):
                    task["approval"]["plan"] = home_consent.describe(data, s)["detail"]
            events = s.scalars(
                select(Event)
                .where(
                    Event.scope == "owner",
                    Event.type == "home.task_changed",
                    text("payload::jsonb->>'id'=:rid").bindparams(rid=rid),
                )
                .order_by(Event.seq.desc())
                .limit(100)
            ).all()
            task["events"] = [dict(json.loads(e.payload), at=e.created_at) for e in reversed(events)]
            return task

    @router.post("/{rid}/{op}")
    def control(rid: str, op: Operation, body: HomeTaskRevision):
        return _control(home, rid, op, body.revision)

    return router
