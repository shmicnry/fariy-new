"""Host-side desktop handoff, shared by API and worker. No screen content here."""
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from .service import fail
from .store import Record, view


_STAGES = {
    "starting": "正在检查桌面操作条件",
    "opening": "正在打开目标应用",
    "observing": "正在核对目标窗口",
    "waiting": "正在等待页面稳定",
    "advancing": "正在切换作品",
    "verifying": "正在回读操作结果",
    "replanning": "原步骤已变化，正在重新核实可用操作",
    "recovering": "前台短暂切换，正在核对原窗口",
    "acting": "正在执行已授权的操作",
    "scanning": "正在观察已授权窗口",
}
_RESULTS = {
    "skill_found":"已找到匹配的结果。", "skill_selected":"已核对目标栏目。",
    "skill_playing":"已核实目标的播放进度。", "skill_opened":"已核实正文页。",
    "feed_verified": "已核对作品页面，未核实观看时长或内容。",
    "feed_unverified": "未能核对全部作品页面，已停止切换。",
    "playback_unverified": "未能核实播放进度。",
    "playback_progress_verified": "已核实播放进度。",
    "foreground_verified": "已核对目标应用在前台。",
    "foreground_observed": "已核对前台窗口。",
    "button_pressed": "已按下指定按钮。",
    "input_posted_effect_unverified": "已发出操作，画面变化尚未核实。",
}


def _row(s):
    return s.scalar(select(Record).where(
        Record.scope == "owner", Record.kind == "home_desktop_control",
    ))


def state(s):
    row = _row(s)
    return (row.status == "paused", row.revision) if row else (False, 0)


def require_available(s, expected=None):
    paused, revision = state(s)
    if paused or expected is not None and expected != revision:
        fail(409, "desktop_paused")
    return revision


def snapshot(s):
    from . import desktop_plan
    from .home import _rows, host_active, preferences
    from .home_tasks import _receipt, _tasks
    from .initiative import DATA
    from .home_policy import LABELS

    paused, revision = state(s)
    enabled = preferences(s)[0].desktop_enabled and host_active(s)
    # Only fixed stage names and aggregate counts are public. Even an owner
    # status poll does not enumerate windows or start a bridge process.
    last = s.scalar(_rows("home_activity").where(
        DATA["desktop_revision"].astext.is_not(None)
    ).limit(1))
    info = view(last) if last else {}
    now = datetime.now(UTC)
    expired = bool(last and last.status == "running" and info.get("desktop_started_at")
                   and now - datetime.fromisoformat(info["desktop_started_at"]) >= timedelta(minutes=10))
    running = bool(last and last.status == "running" and not expired)
    stopping = running and (not enabled or info["desktop_revision"] != revision or info.get("desktop_stop"))
    pending = ("queued", "awaiting_approval")
    task = s.scalar(_tasks().where(DATA["desktop"].astext == "true").order_by(
        (Record.status == "running").desc(), Record.status.in_(pending).desc(),
        Record.created_at.desc(), Record.id.desc(),
    ).limit(1))
    # A worker claim precedes the idle check and activity receipt. Only a
    # receipt proves native execution, even when another plan is waiting.
    claim = view(task) if task and task.status == "running" and not running else None
    preparing = claim is not None and _receipt(s, claim) is None
    use_task = bool(task and not running and (
        preparing or not last or task.status in pending or task.created_at > last.created_at
    ))
    if use_task:
        expired = preparing and now >= datetime.fromisoformat(claim["lease_until"])
    stage = info.get("desktop_stage", "starting") if running else "idle"
    done = info.get("desktop_completed", 0)
    total = info.get("desktop_total", 0)
    if paused:
        stage = "paused"
        summary = "你已接管 Mac。后续桌面操作已暂停，已发出的动作可能已生效。"
    elif expired:
        stage = "unknown"
        summary = "上次桌面操作超时，结果待核实。不会自动重做。"
    elif stopping:
        stage, done, total = "stopping", 0, 0
        summary = "正在停止旧任务，已发出的动作可能已生效。"
    elif running:
        summary = LABELS[info["activity"]] + " · " + _STAGES.get(stage, _STAGES["starting"])
        if total:
            summary += (f"，已完成 {done}/{total} 步" if info.get("desktop_labels")
                        else f"，已核对 {done}/{total} 个页面")
    elif not enabled:
        summary = "居家桌面操作尚未开启。"
    elif preparing:
        if claim.get("desktop_revision", 0) != revision:
            stage, summary = "stopping", "已接管过 Mac，正在停止旧任务。"
        else:
            stage, summary = "dispatching", "正在准备 Mac 任务，尚未收到桌面操作回执。"
    elif task and task.status in pending:
        summary = ("有 Mac 任务待确认，请在「Fairy 的家」核对授权请求。"
                   if task.status == "awaiting_approval" else "有 Mac 任务正在排队，尚未执行。")
    elif use_task and task.status == "blocked":
        summary = ("无法确认 Mac 桌面空闲，任务未执行。请检查桌面会话和空闲状态。"
                   if view(task).get("code") == "desktop_busy" else "任务受阻，请到「Fairy 的家」查看任务记录。")
    elif use_task:
        summary = {
            "paused": "Mac 任务已暂停，不会自动恢复。",
            "cancelled": "Mac 任务已取消。",
            "unknown": "Mac 任务结果待核实，不会自动重做。",
            "failed": "Mac 任务失败，请查看任务记录。",
        }.get(task.status, "没有可核实的桌面操作回执。")
    elif last:
        outcome = {
            "cancelled": "上次操作已停止，已发出的动作可能已生效。",
            "unknown": "上次操作结果待核实，不会自动重做。",
            "blocked": "上次操作遇到阻碍，请查看求助或活动记录。",
            "completed": "上次操作已结束。" + _RESULTS.get(info.get("verification"), "请在活动记录中核对结果。"),
        }.get(last.status, "当前没有桌面活动。")
        summary = outcome
    else:
        summary = "当前没有桌面活动。"
    plan, vision = desktop_plan.describe(task, None if use_task else last, info, revision)
    if expired or paused or not enabled:
        vision = None
        if expired and plan:
            plan["status"] = "unknown"
    elif plan and not use_task and plan["status"] == "blocked":
        summary = f"已完成 {plan['completed']}/{len(plan['steps'])} 步。" + info.get("summary", summary)
    elif plan and not use_task and plan["status"] == "completed":
        summary = f"已完成 {plan['completed']} 步 Mac 操作。"
    attention = None
    if plan and not use_task and info.get("desktop_observed_at"):
        verified = plan["completed"]
        unconfirmed = int(verified < len(plan["steps"]) and bool(info.get("desktop_issued"))
                          and (expired or plan["status"] in ("running", "unknown", "cancelled", "blocked")))
        left = len(plan["steps"]) - verified - unconfirmed
        attention = dict(source="mac_window", completed=verified, uncertain=unconfirmed, remaining=left,
                         observed_at=info["desktop_observed_at"],
                         summary=f"已核对 {verified} 步，{unconfirmed} 步待核实，{left} 步尚未执行。")
        if unconfirmed and (paused or expired or not running):
            summary += attention["summary"]
    evidence = None
    proof = info.get("window_evidence")
    if (isinstance(proof, dict) and enabled and not (paused or use_task or expired or running)
            and last and task and task.status == last.status == "completed"
            and plan and plan["completed"] == len(plan["steps"]) and info.get("desktop_revision") == revision
            and not info.get("desktop_stop") and info.get("verification") == "skill_found"
            and _receipt(s, view(task)) is last and info.get("desktop_observed_at")):
        observed = datetime.fromisoformat(info["desktop_observed_at"])
        limits = dict(checks=32, rereads=32, switches=12, documents=4)
        if (timedelta() <= now - observed < timedelta(minutes=10)
                and all(type(proof.get(k)) is int and 0 <= proof[k] <= limit for k, limit in limits.items())
                and 0 < proof["checks"] and proof["rereads"] <= proof["checks"]):
            evidence = dict(source="window_verification", **{k:proof[k] for k in limits})
    return dict(evidence=evidence, attention=attention, enabled=enabled, paused=paused, revision=revision, running=running, plan=plan, vision=vision,
                stage=stage, completed=done if running else 0, total=total if running else 0,
                summary=summary)


def spoken_status(s):
    state = snapshot(s)
    vision = state["vision"]
    return state["summary"] + ("上次窗口采样结果为" + vision["summary"] if vision else "")


def change(db, s, pause, expected):
    set_paused(db, s, pause, expected)
    return snapshot(s)


def set_paused(db, s, pause, expected):
    """Serialize handoff with task admission. Resume never releases old work."""
    from .home import _change
    from .home_tasks import _tasks, _transition
    from .initiative import DATA

    row = _row(s)
    if expected != (row.revision if row else 0):
        fail(409, "revision_conflict")
    if pause == bool(row and row.status == "paused"):
        return
    target = "paused" if pause else "active"
    if row:
        _change(row, target)
    else:
        row = db.add(s, "owner", "home_desktop_control", {}, status=target)
    if pause:
        # A queued desktop grant must get a new approval after takeover.
        # Leave live attempts reserved until they report a result or time out.
        for task in s.scalars(_tasks().where(
            Record.status.in_(("queued", "awaiting_approval")),
            DATA["desktop"].astext == "true",
        )):
            _transition(db, s, task, "pause", "paused", approved=False, grant_id=None, code="desktop_paused")
    db.emit(s, "owner", "home.desktop_changed", {"paused": pause, "revision": row.revision})


def progress(db, rid, stage, completed=0, total=0, *, vision=None, issued=False):
    from .home import _change
    from .document_roles import MAX_TARGETS
    if stage not in _STAGES or not 0 <= completed <= total <= 2 * MAX_TARGETS:
        raise ValueError("invalid desktop progress")
    with db.tx() as s:
        row = s.get(Record, rid)
        if not row or row.status != "running" or row.scope != "owner" or row.kind != "home_activity":
            fail(409, "home_stopped")
        require_available(s, view(row)["desktop_revision"])
        if view(row).get("desktop_stop"):
            fail(409, "desktop_interrupted")
        if total > 5 and total != len(view(row).get("desktop_labels", [])):
            raise ValueError("missing desktop plan")
        extra = {"desktop_vision": vision} if vision else {}
        _change(row, "running", desktop_stage=stage, desktop_observed_at=datetime.now(UTC).isoformat(),
                desktop_issued=issued, desktop_completed=completed, desktop_total=total, **extra)
