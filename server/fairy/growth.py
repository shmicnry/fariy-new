"""Private improvement journal for verified reminder rules and local model guidance."""
from datetime import datetime, timedelta, timezone
import json
import logging

from sqlalchemy import select

from . import growth_lab, growth_reflection
from .service import fail
from .store import Record, now, uid

_SCOPE = "growth_private"
_SETTINGS = "growth_settings"
_TASK = "growth_task"
_LIMIT = 80
_DAILY = 8
_LEASE = timedelta(minutes=3)
ISSUES = {
    "unverified_action": ("核对办事结果", "回复声称完成或承诺执行，但没有相应操作回执。"),
    "false_denial": ("核对能力说明", "模型否认了已有能力。已用本机能力和当前配置纠正答复。"),
    "missed_action": ("检查漏办的请求", "可能遗漏了办事请求，已要求澄清。"),
    "plan_mismatch": ("核对任务理解", "模型提议的事项和时间无法逐项核实，整组暂缓执行。"),
    "unparsed_briefing": ("检查简报订阅", "识别出每日简报请求，未能可靠确定订阅条件。"),
    "missing_receipt": ("核对提醒回执", "回复提到提醒能力或完成结果，但没有对应的建卡记录。"),
    "model_failed": ("检查回答失败", "对话处理出错，当前回合没有完成。"),
    "unparsed_schedule": ("改进时间和事项识别", "有提醒意图，未能可靠地匹配时间和事项。"),
}


def _query(kind):
    return select(Record).where(Record.scope == _SCOPE, Record.kind == kind)


def _settings(s):
    return s.scalar(_query(_SETTINGS))


def settings(s):
    row = _settings(s)
    return (row.status, row.revision) if row else ("review", 0)


def _tasks(s):
    return list(s.scalars(_query(_TASK).order_by(Record.created_at, Record.id)))


def _save(db, s, row, data, status, summary):
    stamp = now()
    data.update(summary=summary, updated_at=stamp)
    if row.status != status or not data.get("history"):
        entry = dict(status=status, at=stamp, summary=summary, digest=(data.get("report") or {}).get("digest"))
        data["history"] = [*data.get("history", [])[-23:], entry]
    row.payload = json.dumps(data, ensure_ascii=False)
    row.status = status
    row.revision += 1
    db.emit(s, "owner", "evolution.growth_changed", {"id": row.id})


def _stop(db, s, row, reason):
    _save(db, s, row, json.loads(row.payload), "rolled_back", reason)


def rollback_failed(db, s, task_id, revision):
    row = s.scalar(_query(_TASK).where(Record.id == task_id))
    if row and row.status == "active" and row.revision == revision:
        _stop(db, s, row, "实际建卡回执不一致，已撤销本次写入并停用对应规则。")


def set_mode(db, s, mode, revision):
    previous = _settings(s)
    if revision != (previous.revision if previous else 0):
        fail(409, "revision_conflict")
    if previous:
        previous.status = mode
        previous.revision += 1
    else:
        previous = db.add(s, _SCOPE, _SETTINGS, {}, status=mode)
    for row in _tasks(s):
        if mode == "off" and row.status == "active":
            _stop(db, s, row, "成长已关闭，已停用这条规则。")
        elif row.status in ("testing", "queued"):
            _save(db, s, row, json.loads(row.payload), "observed", "模式已变更，原试验已暂停，可手动重测。")
    db.emit(s, "owner", "evolution.growth_changed", {"id": previous.id})


def fence_restore(db, s):
    from . import outlook

    outlook.restore(db, s)
    if _settings(s) or s.scalar(_query(_TASK).limit(1)) or outlook._row(s):
        set_mode(db, s, "off", settings(s)[1])
        for row in _tasks(s):
            if row.status == "review":
                _save(db, s, row, json.loads(row.payload), "observed", "迁移后需要在新环境重测。")


def record(db, s, issue):
    """Never accept transcripts, file paths, errors, model output or executable code."""
    if issue not in ISSUES and not growth_lab.allowed(issue):
        return
    mode, _ = settings(s)
    if mode == "off":
        return
    tasks = _tasks(s)
    for row in tasks:
        data = json.loads(row.payload)
        if data["issue"] == issue:
            if row.status in ("rejected", "rolled_back") or (
                    row.status == "active" and issue not in growth_reflection.LESSONS):
                return
            data["occurrences"] += 1
            _save(db, s, row, data, row.status, data["summary"])
            return
    if len(tasks) >= _LIMIT:
        return
    status = "observed" if mode == "observe" else "queued"
    row = db.add(s, _SCOPE, _TASK, {}, status=status)
    _save(db, s, row, dict(issue=issue, occurrences=1), status,
          "只记录问题，尚未试验。" if status == "observed" else "等待后台验证，不会重放原对话。")


def _valid(data):
    report = data.get("report")
    if data["issue"] in growth_reflection.LESSONS:
        return growth_reflection.valid(data["issue"], report)
    return (growth_lab.allowed(data["issue"]) and growth_lab.valid(report)
            and report["alias"] == data["issue"])


def _actions(status, data, mode):
    if status == "active":
        return ["rollback"]
    if mode == "off":
        return []
    if status in ("failed", "observed", "rolled_back", "rejected"):
        return ["test"] + ([] if status in ("rolled_back", "rejected") else ["reject"])
    if status == "review":
        return (["approve"] if _valid(data) else ["test"]) + ["reject"]
    if status in ("testing", "queued"):
        return ["reject"]
    return []


def _view(row, mode):
    data = json.loads(row.payload)
    issue = data["issue"]
    title, reason = ISSUES.get(issue, ("理解「" + issue + "」", "这类定时提醒需要先确认，尝试学习这一种说法。"))
    report = data.get("report", {})
    kind = "rule" if growth_lab.allowed(issue) or issue in growth_reflection.LESSONS else "draft"
    summary = data["summary"]
    if kind == "rule" and row.status == "review" and not _valid(data):
        summary = "试验所用源码或产物已变化，需要重新测试。"
    return dict(id=row.id, revision=row.revision, title=title, reason=reason, status=row.status, kind=kind,
                updated_at=data["updated_at"], occurrences=data["occurrences"], summary=summary,
                passed=report.get("passed", 0), total=report.get("total", 0), diff=report.get("diff") or None,
                runtime_changed=row.status == "active" and _healthy(data) and mode != "off",
                actions=_actions(row.status, data, mode))


def snapshot(db):
    with db.sessions() as s:
        mode, revision = settings(s)
        tasks = [_view(row, mode) for row in _tasks(s)]
    tasks.sort(key=lambda t: t["updated_at"], reverse=True)
    return dict(mode=mode, revision=revision, tasks=tasks)


def _healthy(data):
    if not _valid(data):
        return False
    alias = data["issue"]
    if alias in growth_reflection.LESSONS:
        return True
    try:
        sample = "明晚八点读书，" + alias
        return (growth_lab.normalize(sample, alias) == "明晚八点读书，记得提醒我"
                and growth_lab.normalize("不用" + sample, alias) == "不用" + sample)
    except Exception:
        return False


def verified_lessons(db):
    """Only load vetted repository strings, never instructions stored in the journal."""
    with db.sessions() as s:
        if settings(s)[0] == "off":
            return []
        lessons = []
        for row in s.scalars(_query(_TASK).where(Record.status == "active")):
            data = json.loads(row.payload)
            if data["issue"] in growth_reflection.LESSONS and _valid(data):
                lessons.append(growth_reflection.LESSONS[data["issue"]])
        return lessons


def active(db, s, alias):
    """Called inside the same serialized transaction that will create the card."""
    mode, _ = settings(s)
    if mode != "off":
        for row in s.scalars(_query(_TASK).where(Record.status == "active")):
            data = json.loads(row.payload)
            if data["issue"] == alias:
                if _healthy(data):
                    return row
                _stop(db, s, row, "版本或运行检查不通过，已恢复确认流程。")
    return None


def _activate(db, s, row, data):
    if _healthy(data):
        summary = ("已启用本地回答提示，不会修改权限或重放旧请求。" if data["issue"] in growth_reflection.LESSONS
                   else "已通过隔离回放与运行检查。只对今后符合条件的单次提醒生效。")
        _save(db, s, row, data, "active", summary)
    else:
        _save(db, s, row, data, "failed", "源码、补丁或运行检查不一致，未启用。")


def change(db, task_id, action, revision):
    with db.tx() as s:
        row = s.scalar(_query(_TASK).where(Record.id == task_id))
        if not row:
            fail(404, "growth_task_not_found")
        if row.revision != revision:
            fail(409, "revision_conflict")
        data = json.loads(row.payload)
        mode, _ = settings(s)
        if action not in _actions(row.status, data, mode):
            fail(409, "growth_action_unavailable")
        if action == "approve":
            _activate(db, s, row, data)
        elif action == "rollback":
            _stop(db, s, row, "已停用规则，原有卡片不变。")
        elif action == "reject":
            _save(db, s, row, data, "rejected", "已忽略，不会自行重试。")
        elif action == "test":
            data.pop("report", None)
            data["manual"] = True
            _save(db, s, row, data, "queued", "等待后台重新验证。")


def _claim(db):
    with db.tx() as s:
        mode, revision = settings(s)
        if mode == "off":
            return
        clock = datetime.now(timezone.utc)
        tasks = _tasks(s)
        busy = False
        for row in tasks:
            data = json.loads(row.payload)
            if row.status == "active" and not _healthy(data):
                _stop(db, s, row, "运行检查失败，已自动停用，原有卡片不变。")
            if row.status == "testing":
                if clock - datetime.fromisoformat(data["started"]) > _LEASE:
                    _save(db, s, row, data, "failed", "试验中断，未启用，可重新测试。")
                else:
                    busy = True
        if busy:
            return
        recent = [stamp for task in tasks for stamp in json.loads(task.payload).get("attempts", [])
                  if clock - datetime.fromisoformat(stamp) < timedelta(days=1)]
        if len(recent) >= _DAILY:
            return
        for row in tasks:
            if row.status != "queued":
                continue
            data = json.loads(row.payload)
            started = now()
            data.update(run=uid(), started=started, attempts=[*data.get("attempts", [])[-(_DAILY-1):], started])
            _save(db, s, row, data, "testing", "正在隔离环境中生成并核对改动。")
            return row.id, data["run"], data["issue"], revision


def cycle(db):
    """One bounded job. No DB writer lock during generation or testing."""
    job = _claim(db)
    if not job:
        return
    task_id, token, issue, revision = job
    guidance = issue in growth_reflection.LESSONS
    language = growth_lab.allowed(issue) or guidance
    try:
        if guidance:
            report = growth_reflection.build(issue)
        elif language:
            report = growth_lab.build(issue)
        else:
            from . import growth_developer
            report = growth_developer.build(db, issue)
    except Exception as exc:
        logging.getLogger(__name__).warning("Growth check failed: %s", type(exc).__name__)
        report = dict(ok=False, summary="本轮未完成，原版本保持不变。")
    with db.tx() as s:
        row = s.scalar(_query(_TASK).where(Record.id == task_id))
        mode, current = settings(s)
        if not row or row.status != "testing" or current != revision or mode == "off":
            return
        data = json.loads(row.payload)
        if data["run"] != token or data["issue"] != issue:
            return
        data["report"] = report
        manual = data.pop("manual", False)
        if not report["ok"] or (language and not _valid(data)):
            _save(db, s, row, data, "failed", "验证未通过，保留原行为。" if language else report["summary"])
        elif language and mode == "auto" and not manual:
            _activate(db, s, row, data)
        else:
            message = "等待你确认后启用。" if language else "仅供人工审查，不能自动发布。"
            _save(db, s, row, data, "review", report["summary"] + message)
