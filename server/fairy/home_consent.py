"""Owner decisions on exact home tasks. All writes share the caller's owner transaction."""

from __future__ import annotations

import json
import re

from sqlalchemy import text

from . import home, home_tasks
from .home_desktop import _APPLICATIONS, _LOCALIZED
from .home_policy import LABELS
from .knowledge import KnowledgeService
from .service import fail
from .store import Record, view

_ACTIONS = {
    "open": "打开应用", "start": "打开应用", "observe": "核对前台窗口", "scan": "识别窗口文字",
    "next": "切到下一条", "previous": "切到上一条", "play_pause": "切换播放或暂停",
    "up": "按方向键 ↑", "down": "按方向键 ↓", "left": "按方向键 ←", "right": "按方向键 →",
    "click": "点击按钮",
}
_MEDIA = {"read": "书籍", "music": "音乐", "video": "视频"}
_SUSPEND = {
    "login_required", "verification_required", "registration_required",
    "payment_required", "subscription_required", "outcome_unknown",
}
_APPS = {
    alias: name
    for name in ("Calculator", "Chess")
    for alias in (name, _LOCALIZED[name], _APPLICATIONS[name])
}


def _target(task):
    """No wildcard, redirects, implicit application, media, input, or observation grants."""
    if (task.get("desktop_steps") or task["space"] != "life" or task["control"]
            or task["source"] or task.get("knowledge_id")):
        return None
    if spec := task.get("practice"):
        if spec.get("pair") or spec.get("proposed") or spec["goal"] not in ("find", "navigate"):
            return None
        fields = ("kind","space","desktop","activity","action","application","url","control","source")
        return {**{key:task[key] for key in fields},
                "practice":{"identity":spec["identity"], "goal":spec["goal"]}}
    app = _APPS.get(task["application"])
    application = (
        task["kind"] == "activity" and task["desktop"] and task["action"] == "open"
        and not task["url"] and app
        and (task["activity"] == "desktop" or task["activity"] == "game" and app == "Chess")
    )
    post = (
        task["kind"] == "explore" and not task["desktop"] and task["action"] == "start"
        and not task["application"] and task["activity"] in (None, "douyin")
        and re.fullmatch(r"https://www\.douyin\.com/(?:video|note)/[0-9]{1,32}/?", task["url"])
    )
    if application or post:
        fields = ("kind", "space", "desktop", "activity", "action", "application", "url", "control", "source")
        return {key: task[key] for key in fields}
    return None


def _persistent_target(task):
    if task.get("attempts") or task.get("status", "awaiting_approval") != "awaiting_approval":
        return None
    return _target(task)


def describe(task, s=None):
    """Use only validated task fields. No local paths, source hashes or model-provided text."""
    if task.get("practice"):
        from . import software_skills
        return software_skills.describe(task, s)
    if task.get("desktop_steps"):
        from .desktop_plan import labels

        steps = labels(task["desktop_steps"])
        return dict(title="Mac 桌面操作计划", message=f"请核对全部 {len(steps)} 步。仅这一次有效，遇到异常会停下。",
                    detail=" → ".join(steps), persistent=False)
    scope = _persistent_target(task)
    persistent = scope is not None and (s is None or _allowed(s, scope))
    if task["url"]:
        return {
            "title": "收录抖音公开文字", "message": "我想把这条作品的公开网页文字收进生活知识库。",
            "detail": task["url"], "persistent": persistent,
        }
    kind, action = task["activity"], task["action"]
    title = _ACTIONS.get(action, "核对任务")
    target = task["application"] or "按授权列表选择应用"
    if kind in _MEDIA and action in ("start", "open"):
        title = ("打开并尝试播放" if action == "start" else "打开") + _MEDIA[kind]
        target += " · " + ("指定文件" if task["source"] else "从生活目录选择文件")
    elif kind == "read" and action in ("next", "previous"):
        title = "翻到下一页" if action == "next" else "翻到上一页"
    elif action == "click":
        target += f" · 按钮「{task['control']}」"
    return {
        "title": title, "message": f"我想在后端 Mac 上{title}。",
        "detail": f"{LABELS[kind]} · {target}", "persistent": persistent,
    }


def _allowed(s, target):
    config = s.scalar(home._rows("config", "active").limit(1))
    data = view(config) if config else {}
    if target["url"]:
        return KnowledgeService.source_host_allowed(target["url"], data.get("source_allowed_hosts"))
    if target.get("practice"):
        from . import software_skills
        return any(a["name"] == target["application"] for a in software_skills.choices(s))
    app = _APPS[target["application"]]
    return data.get("mac_execute") is True and any(
        _APPS.get(name) == app for name in data.get("mac_allowed_apps", [])
    )


def _active():
    return home._rows("home_consent", "active")


_ROUTINE = {"scope": "installed_low_risk"}


def _routine(s):
    return s.scalar(_active().where(
        text("payload::jsonb->'target' = CAST(:routine AS jsonb) AND payload::jsonb->>'host' = :host")
        .bindparams(routine=json.dumps(_ROUTINE), host=home.machine_id())
    ).limit(1))


def _enabled(s):
    row = s.scalar(home._rows("config", "active").limit(1))
    config = view(row) if row else {}
    return row.revision if config.get("mac_execute") and config.get("mac_installed_apps") else None


def enable_routine(db, s, revision):
    prefs = home.check_enabled(s)
    if _enabled(s) != revision:
        fail(409, "revision_conflict")
    if not prefs.desktop_enabled or not prefs.autonomous or "desktop" not in prefs.activities:
        fail(403, "home_activity_denied")
    grant = _routine(s)
    if not grant:
        grant = db.add(s, "owner", "home_consent", {
            "target": _ROUTINE, "host": home.machine_id(), "policy_revision": None,
        })
        db.emit(s, "owner", "home.consent_changed", {"id":grant.id, "status":grant.status})
    return {"id":grant.id, "revision":grant.revision}


def routine(s, task):
    """Only a new single application activity, with a live, unambiguous app identity."""
    if (task["kind"] != "activity" or task["space"] != "life" or not task["desktop"]
            or task["activity"] != "desktop" or task["action"] not in ("open", "observe")
            or not task["application"] or task["control"] or task["url"] or task["source"]
            or task.get("knowledge_id") or task.get("desktop_steps")):
        return None
    grant = _routine(s)
    if not grant or not _enabled(s) or not home.check_enabled(s).autonomous:
        return None
    from . import mac_bridge, software_engine, software_skills
    identity = mac_bridge.launch_identity(task["application"])
    if (not identity or identity[0].casefold() in software_skills.DENIED
            or identity[0] != _APPLICATIONS.get(task["application"], identity[0])):
        return None
    if spec := task.get("practice"):
        subject = spec["subject"]
        if (spec.get("pair") or spec.get("proposed") or task["action"] != "observe" or spec["identity"] != identity
                or spec["goal"] not in ("find", "navigate", "read", "play")
                or not software_engine.subject_ok(subject)
                or software_engine.RISK.search(software_engine.norm(subject))
                or re.search(r"隐私|身份证|银行卡|病历|住址|手机号|私信|聊天记录|密钥|验证码|账户|账号", subject)):
            return None
    return grant, identity


def disable_routine(db, s):
    if grant := _routine(s):
        _retire(db, s, grant)


def lookup(s, task):
    """Called only after _policy has checked this host, activity and current revisions."""
    target = _target(task)
    if not target:
        return None
    return s.scalar(_active().where(text("""
        payload::jsonb->'target' = CAST(:target AS jsonb)
        AND payload::jsonb->>'host' = :host
        AND payload::jsonb->'policy_revision' = CAST(:policy AS jsonb)
    """).bindparams(
        target=json.dumps(target), host=home.machine_id(), policy=json.dumps(task["policy_revision"])
    )).limit(1))


def require_current(s, task):
    """Re-check before claiming, dispatching and publishing. A new grant cannot revive an old one."""
    if task.get("grant_id"):
        if task.get("routine_apps"):
            match = routine(s, task)
            if not match or match[0].id != task["grant_id"] or match[1] != task["installed_target"]:
                fail(409, "consent_revoked")
            return
        grant = lookup(s, task)
        if not grant or grant.id != task["grant_id"]:
            fail(409, "consent_revoked")


def decide(db, s, task_row, choice):
    row = task_row
    if (
        row is None or row not in s or row.scope != "owner"
        or row.kind != "home_task" or row.status != "awaiting_approval"
    ):
        fail(409, "task_transition_denied")
    task = view(row)
    if choice == "reject":
        home_tasks._transition(db, s, row, "cancel", "cancelled", approved=False)
        return
    if choice not in ("allow_once", "allow_always") or not (task["desktop"] or task["url"]):
        fail(409, "task_transition_denied")
    policy = home_tasks._policy(s, task)
    if policy != task["policy_revision"]:
        fail(409, "approval_expired")
    grant = None
    if choice == "allow_always":
        target = _persistent_target(task)
        if not target or not _allowed(s, target):
            fail(403, "persistent_consent_denied")
        grant = lookup(s, task)
        if not grant:
            grant = db.add(s, "owner", "home_consent", {
                "target": target, "host": home.machine_id(), "policy_revision": policy,
            })
            db.emit(s, "owner", "home.consent_changed", {"id": grant.id, "status": grant.status})
    home_tasks._transition(
        db, s, row, "approve", "queued", approved=True, grant_id=grant.id if grant else None,
        interruptions=0,
    )


def grants(s):
    settings, host = home.preferences(s)
    if not settings.enabled or host != home.machine_id():
        return []
    revision = home_tasks._policy_revision(s, settings, "life", include_config=True)
    result = []
    for row in s.scalars(_active()):
        data = view(row)
        if data["target"] == _ROUTINE:
            if data["host"] == host and _enabled(s):
                result.append(dict(id=row.id, revision=row.revision, created_at=row.created_at,
                    title="Mac 日常应用操作", detail="现有和以后安装的应用可打开、核对窗口、搜索、进入栏目、阅读和播放。登录、特殊权限及高风险操作需另行处理。"))
            continue
        if data["host"] != host or data["policy_revision"] != revision:
            continue
        card = describe(data["target"])
        if card["persistent"]:
            result.append({
                "id": row.id, "revision": row.revision, "created_at": row.created_at,
                "title": card["title"], "detail": card["detail"],
            })
    return result


def _retire(db, s, row):
    states = ("queued", "blocked") if view(row)["target"] == _ROUTINE else ("queued",)
    home._change(row, "revoked", target=None)
    db.emit(s, "owner", "home.consent_changed", {"id": row.id, "status": row.status})
    affected = home_tasks._tasks().where(
        Record.status.in_(states), text("payload::jsonb->>'grant_id' = :rid").bindparams(rid=row.id)
    )
    for job in s.scalars(affected):
        home_tasks._transition(
            db, s, job, "pause", "paused", approved=False, grant_id=None, code="consent_revoked"
        )


def revoke(db, s, rid, revision):
    row = s.get(Record, rid)
    if not row or row.scope != "owner" or row.kind != "home_consent":
        fail(404, "record_not_found")
    if row.status != "active" or row.revision != revision:
        fail(409, "revision_conflict")
    _retire(db, s, row)


def suspend_if_unsafe(db, s, task):
    # A gate in one application blocks that task, not unrelated software.
    if task.get("routine_apps"):
        return
    if task.get("grant_id") and (task["status"] == "unknown" or task["code"] in _SUSPEND):
        grant = s.scalar(_active().where(Record.id == task["grant_id"]))
        if grant:
            _retire(db, s, grant)


def fence(db, s):
    for row in s.scalars(_active()):
        _retire(db, s, row)
