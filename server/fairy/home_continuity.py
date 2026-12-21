"""An owner workspace for handing off existing tasks. No scheduler or device grants."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text

from . import home_tasks, storage_layout
from .home import check_enabled
from .home_routes import private
from .home_spaces import Space, policy
from .initiative import ZONE
from .service import fail
from .store import Record, view
from .worker import read_home_status, read_status

_PAGE = 25
_DAYS = 45
_CONTROL = Literal["pause", "resume", "recheck", "cancel"]
_HEALTH = {
    "missing": "尚未收到心跳。请确认后端 Mac 已唤醒，后台服务已启动。",
    "offline": "后台进程已离线。请在后端 Mac 恢复服务，再刷新这里。无需重新创建任务。",
    "stale": "超过两分钟没有新心跳。请检查后端 Mac 是否休眠，唤醒后观察心跳是否更新。",
    "invalid": "无法核实心跳时间。请检查后端时钟与服务状态。",
    "degraded": "后台服务报告异常。请检查服务及数据库连接，等待下一次正常心跳。",
    "running": "",
}
_HELP = {
    "home_preferences_changed": "居家设置或授权范围已变化。请核对新设置，再重新检查任务。",
    "home_activity_denied": "请核对居家活动和桌面权限，再重新检查任务。",
    "space_tool_disabled": "请先恢复当前空间的工具权限。",
    "desktop_busy": "请等后端 Mac 空闲后再重新检查任务。",
    "login_required": "请在后端 Mac 自行登录，再重新检查任务。",
    "task_interrupted": "任务多次中断。请检查后台心跳和已保存的进度，再重新检查任务。",
}


class _Change(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    space: Space
    revision: int = Field(ge=1)


def _now():
    return datetime.now(UTC)


def _instant(value):
    if isinstance(value, str):
        try:
            stamp = datetime.fromisoformat(value)
            if stamp.tzinfo:
                return stamp.astimezone(UTC)
        except (ValueError, OverflowError):
            pass
    return None


def worker_summary(directory, now=None):
    now = now or _now()
    try:
        raw = read_status(directory, include_home=True)
    except (OSError, ValueError, OverflowError, AttributeError, TypeError):
        raw = {}
    item = raw if isinstance(raw, dict) else {}
    pulse = _instant(item.get("heartbeat_at"))
    started = _instant(item.get("started_at"))
    age = int((now - pulse).total_seconds()) if pulse else None
    if raw is None:
        state = "missing"
    elif item.get("alive") is False:
        state = "offline"
    elif (
        not pulse
        or age < -5
        or (started and started > pulse)
        or item.get("alive") is not True
    ):
        state = "invalid"
    elif age > 120:
        state = "stale"
    elif item.get("status") in ("running", "degraded"):
        state = item["status"]
    else:
        state = "invalid"
    cycle = item.get("cycle")
    result = {
        "status": state,
        "advice": _HEALTH[state],
        "heartbeat_at": pulse.isoformat() if pulse else None,
        "age_seconds": max(age, 0) if age is not None else None,
        "started_at": started.isoformat() if started else None,
        "cycle": cycle if type(cycle) is int and cycle >= 0 else None,
    }
    # A rollback past startup invalidates wall-clock uptime but not a monotonic
    # timeout. Only trust it while the same heartbeat is fresh and live.
    if (
        item.get("alive") is True
        and item.get("status") in ("running", "degraded")
        and age is not None
        and -5 <= age <= 120
        and "home_stalled_seconds" in item
    ):
        result["home_stalled_seconds"] = item["home_stalled_seconds"]
    return result


def _counts(s, space, now):
    # Aggregate across the entire space, even when the visible list is paginated.
    midnight = now.astimezone(ZONE).replace(hour=0, minute=0, second=0, microsecond=0)
    backlog = (
        s.execute(
            text("""
        WITH tasks AS (
            SELECT status, payload::jsonb->>'due_at' AS due_at,
                   payload::jsonb->>'lease_until' AS lease_until
            FROM records WHERE scope='owner' AND kind='home_task'
              AND payload::jsonb->>'space'=:space AND status NOT IN ('cancelled','completed')
        )
        SELECT count(*) AS open,
            count(*) FILTER (WHERE status='queued') AS queued,
            count(*) FILTER (WHERE status='queued' AND due_at <= :now) AS due,
            count(*) FILTER (WHERE status='queued' AND due_at < :midnight) AS carried,
            min(due_at) FILTER (WHERE status='queued' AND due_at <= :now) AS oldest_due_at,
            count(*) FILTER (WHERE status='running') AS running,
            count(*) FILTER (WHERE status='running' AND lease_until <= :now) AS expired,
            count(*) FILTER (WHERE status='paused') AS paused,
            count(*) FILTER (WHERE status='awaiting_approval') AS awaiting_approval,
            count(*) FILTER (WHERE status IN ('failed','blocked','unknown')) AS attention
        FROM tasks
        """),
            {
                "space": space,
                "now": now.isoformat(timespec="microseconds"),
                "midnight": midnight.astimezone(UTC).isoformat(timespec="microseconds"),
            },
        )
        .mappings()
        .one()
    )
    history = (
        s.execute(
            text("""
        SELECT count(DISTINCT t.id) FILTER (WHERE e.payload::jsonb->>'status'='completed') AS completed,
            count(DISTINCT t.id) FILTER (WHERE e.payload::jsonb->>'status'='cancelled') AS cancelled,
            count(DISTINCT t.id) FILTER (WHERE e.payload::jsonb->>'event'='recovered') AS recovered,
            count(DISTINCT t.id) FILTER (WHERE e.payload::jsonb->>'event'='interrupted'
                OR e.payload::jsonb->>'status' IN ('unknown','blocked','failed')) AS incidents
        FROM events e JOIN records t ON t.id=e.payload::jsonb->>'id'
        WHERE e.scope='owner' AND e.type='home.task_changed'
          AND CAST(e.created_at AS timestamptz) > :since AND CAST(e.created_at AS timestamptz) <= :now
          AND t.kind='home_task' AND t.scope='owner' AND t.payload::jsonb->>'space'=:space
        """),
            {"space": space, "since": now - timedelta(days=_DAYS), "now": now},
        )
        .mappings()
        .one()
    )
    return dict(backlog), {"days": _DAYS, **history}


def _expired(task, now):
    if task["status"] != "running":
        return False
    until = _instant(task.get("lease_until"))
    return not until or until <= now


def _actions(task, expired):
    status = task["status"]
    if status in home_tasks.TERMINAL or expired:
        return []
    if status == "unknown":
        return ["recheck"]
    if home_tasks.multi_step(task) and task["attempts"] and status in ("blocked", "failed", "paused"):
        return ["cancel"]
    if status == "paused":
        return ["resume", "cancel"]
    if status in ("blocked", "failed", "awaiting_approval"):
        return ["recheck", "cancel"]
    if status == "queued" or (status == "running" and not task["desktop"]):
        return ["pause", "cancel"]
    return ["cancel"]


def _item(task, now, sources, tools, session=None):
    # Deliberately omit URLs, target applications, dispatch keys, raw errors and source text.
    item = {
        key: task[key]
        for key in (
            "id",
            "revision",
            "kind",
            "activity",
            "action",
            "space",
            "status",
            "attempts",
            "due_at",
            "checkpoint",
        )
    }
    status = task["status"]
    expired = _expired(task, now)
    actions = _actions(task, expired)
    needs_approval = bool(task["desktop"] or task.get("url"))
    source_missing = task["kind"] == "learn" and task["knowledge_id"] not in sources
    if task["kind"] == "learn" and not source_missing:
        item["knowledge_id"] = task["knowledge_id"]
    if expired:
        step = "执行期限已过。等后台核对上次回执，不要重复提交。"
    elif status == "unknown":
        step = "上次操作可能已执行。仅核对原回执，不会重发。"
        if session and (observed := home_tasks.goal_observed_at(session, task, now)):
            item["goal_observed_at"] = observed
            step = "刚核对到目标窗口在前台。原操作结果仍未知，不会重发。"
    elif status == "cancelled":
        step = "已取消，不会继续执行。"
    elif status == "completed":
        step = "已完成，保留最终检查点。"
    elif source_missing or (task["kind"] == "learn" and "learn" not in tools):
        step = (
            "来源已撤回，请选择有效版本。"
            if source_missing
            else "请先恢复这个空间的学习权限。"
        )
        actions = ["cancel"]
    elif status == "awaiting_approval":
        step = "请在「任务与续办」按计划时间找到任务，核对目标后由主人批准。"
    elif status in ("blocked", "failed"):
        step = _HELP.get(task.get("code"), "请检查来源及权限，再重新检查任务。")
    elif status == "running":
        step = "后端正在处理，下一次保存进度后可在其他设备查看。"
    elif status == "paused" and needs_approval:
        step = "继续后仍需在「任务与续办」核对目标并重新批准。"
    elif task["kind"] == "learn":
        step = (
            "核对已摘录的片段并验证样例。"
            if task["checkpoint"]
            else "从当前版本提取有出处的片段。"
        )
        if status == "paused":
            step = "继续后将" + step
    elif status == "paused":
        step = "已保留进度和计划时间。请在任一已登录的主人设备上选择继续。"
    elif _instant(task["due_at"]) > now:
        step = "保留原定时间，到期后由后台处理。"
    else:
        step = "等待后台从上次确认的进度处理，无需新建任务。"
    return {**item, "expired": expired, "actions": actions, "next_step": step}


def _board(s, space, now, offset):
    backlog, history = _counts(s, space, now)
    query = home_tasks._tasks().where(
        text("payload::jsonb->>'space'=:space").bindparams(space=space)
    )
    active = s.scalars(
        query.where(Record.status.not_in(home_tasks.TERMINAL))
        .order_by(
            text(
                "CASE status WHEN 'unknown' THEN 0 WHEN 'paused' THEN 1 WHEN 'queued' THEN 3 ELSE 2 END"
            ),
            text("payload::jsonb->>'due_at'"),
            Record.id,
        )
        .offset(offset)
        .limit(_PAGE)
    )
    closed = s.scalars(
        query.where(Record.status.in_(home_tasks.TERMINAL))
        .order_by(Record.created_at.desc(), Record.id.desc())
        .limit(5)
    )
    tasks, recent = list(map(view, active)), list(map(view, closed))
    # Check visibility in one query without loading whole documents or grants.
    ids = {
        task["knowledge_id"] for task in [*tasks, *recent] if task["kind"] == "learn"
    }
    sources = (
        set(
            s.scalars(
                select(Record.id).where(
                    Record.scope == "owner",
                    Record.kind == "home_knowledge",
                    Record.status == "active",
                    Record.id.in_(ids),
                    text("coalesce(payload::jsonb->>'space','life')=:space").bindparams(
                        space=space
                    ),
                )
            )
        )
        if ids
        else set()
    )
    tools = policy(s, space)["tools"]
    count = backlog["open"]
    return {
        "space": space,
        "as_of": now.isoformat(),
        "backlog": backlog,
        "history": history,
        "selection": "none" if not count else "single" if count == 1 else "choose",
        "tasks": [_item(task, now, sources, tools, s) for task in tasks],
        "recent": [_item(task, now, sources, tools) for task in recent],
        "next_offset": offset + _PAGE if offset + _PAGE < count else None,
    }


def continuity_routes(home, owner, state_dir=None):
    router = APIRouter(
        prefix="/home/continuity", dependencies=[Depends(owner), Depends(private)]
    )
    directory = state_dir or str(storage_layout.state_dir())

    @router.get("")
    def read(space: Space = "life", offset: int = Query(0, ge=0)):
        now = _now()
        with home.db.sessions() as s:
            s.execute(
                text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            )
            check_enabled(s)
            board = _board(s, space, now, offset)
        return {
            **board,
            "worker": worker_summary(directory, now),
            "home_cycle": read_home_status(directory),
        }

    @router.post("/{rid}/{op}")
    def control(rid: UUID, op: _CONTROL, body: _Change):
        result = None
        with home.db.tx() as s:
            check_enabled(s)
            row = home.get(s, str(rid), "home_task")
            task = view(row)
            if task["space"] != body.space:
                fail(404, "record_not_found")
            if task["revision"] != body.revision:
                fail(409, "revision_conflict")
            if op not in _actions(task, _expired(task, _now())):
                fail(409, "task_transition_denied")
            # An activity receipt may have committed just before an interruption.
            # Finalize that receipt under the owner lock without another dispatch.
            if op in ("resume", "recheck") and row.status != "unknown":
                receipt = home_tasks._receipt(s, task)
                if receipt and receipt.status == "completed":
                    result = home_tasks._recover(home.db, s, row)
                elif receipt and receipt.status in ("running", "unknown"):
                    fail(409, "outcome_unknown")
        # Space is immutable. The engine rechecks revision under its owner lock,
        # runs its live policy checks and fences unfinished external actions.
        if result is None:
            result = home_tasks._control(home, str(rid), op, body.revision)
        return {
            key: result[key]
            for key in ("id", "space", "revision", "status", "checkpoint")
        }

    return router
