"""Owner-only help tickets and their links to the existing activity/task ledger."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select

from . import home, home_tasks, initiative
from .home_policy import HELP, LABELS, help_text
from .service import fail
from .store import Record, view

KINDS = ("home_help", "home_request")
TTL = timedelta(hours=24)
LATER = timedelta(hours=1)


class Revision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: int = Field(ge=1)


class HelpDecision(Revision):
    choice: Literal["allow_once", "allow_always", "reject", "snooze", "reopen", "handled", "check", "select"]
    option: Literal["login", "register", "skip"] | None = None

    @model_validator(mode="after")
    def valid_selection(self):
        if (self.choice == "select") != (self.option is not None):
            raise ValueError("invalid_request_option")
        return self


def _now():
    return datetime.now(UTC)


def _new(db, s, kind, activity, code, **extra):
    row = db.add(s, "owner", kind, dict(
        activity=activity, code=code, message=help_text(activity, code),
        expires_at=(_now() + TTL).isoformat(), **extra,
    ))
    db.emit(s, "owner", "home.help_requested", {"id": row.id})
    return row


def ask(db, s, activity, code, *, source="", operation="", application=""):
    # Keep only a fixed diagnostic and the opaque shelf key. Neither prompts
    # nor the content of a window may generate actions or untrusted card text.
    code = code if code in HELP and code != "task_approval" else "other"
    source = source if re.fullmatch("[a-f0-9]{64}", source) else ""
    from .home_desktop import _APPLICATIONS, _LOCALIZED

    known_apps = {*_APPLICATIONS, *_APPLICATIONS.values(), *_LOCALIZED.values()}
    application = application if not application or application in known_apps else None
    for row in s.scalars(home._rows("home_help", "active")):
        data = view(row)
        if (data["activity"] != activity or data.get("task_id")
                or data.get("operation", "") != operation or data.get("application", "") != application):
            continue
        if data["code"] == code and data.get("source", "") == source:
            return row
        if not data.get("decision"):
            home._change(row, "resolved", outcome="活动遇到了新的情况，原求助已结束。")
    return _new(db, s, "home_help", activity, code, source=source, operation=operation,
                application=application)


def _requests():
    return select(Record).where(Record.scope == "owner", Record.kind.in_(KINDS)).order_by(
        Record.created_at.desc(), Record.id.desc()
    )


def _linked(s, row):
    return s.scalars(_requests().where(
        Record.status == "active", initiative.DATA["task_id"].astext == row.id,
    )).all()


def propose_task(db, s, row):
    task = view(row)
    return _new(db, s, "home_request", task["activity"] or "douyin", "task_approval",
                task_id=row.id, task_revision=row.revision)


def blocked_task(db, s, row):
    task = view(row)
    if task.get("practice", {}).get("lesson"):
        from .skill_growth import GATES
        if task["code"] not in GATES:
            return
    if task.get("routine_apps") and task["code"] in {
        "skill_unverified", "skill_ambiguous", "desktop_interrupted", "stale_control", "focus_mismatch"
    }:
        return  # Preserve the failed receipt without asking for an unrelated permission.
    if home_tasks.multi_step(task):
        return  # Never restore an already attempted plan from a single-step help card.
    code = task["code"]
    if (task["space"] != "life" or code not in HELP or code in ("outcome_unknown", "task_approval")
            or task["kind"] not in ("activity", "explore")):
        return
    activity = task["activity"] or ("douyin" if task.get("url") else None)
    if activity not in LABELS:
        return
    if task["kind"] == "activity":
        receipt = home_tasks._receipt(s, task)
        if not receipt or receipt.status != "blocked" or view(receipt)["verification"] != code:
            return
    source = task["source"] if code == "home_source_unavailable" else ""
    _new(db, s, "home_help", activity, code, source=source,
         task_id=row.id, task_revision=row.revision)


def sync_task(db, s, row):
    """Called inside the task transition. Invalidate superseded decisions atomically."""
    for item in _linked(s, row):
        if view(item)["task_revision"] == row.revision:
            return
        home._change(item, "resolved", outcome="原任务状态已更新，这张卡片已关闭。")
        db.emit(s, "owner", "home.request_changed", {"id": item.id})
    if row.status == "awaiting_approval":
        propose_task(db, s, row)
    elif row.status == "blocked":
        blocked_task(db, s, row)


def _task(s, data):
    task = s.get(Record, data["task_id"]) if data.get("task_id") else None
    if task and task.scope == "owner" and task.kind == "home_task":
        return task
    return None


def _current(s, data):
    if not data.get("task_id"):
        return True
    row = _task(s, data)
    expected = "awaiting_approval" if data["code"] == "task_approval" else "blocked"
    if not row or row.revision != data["task_revision"] or row.status != expected:
        return False
    try:
        return home_tasks._policy(s, view(row)) == view(row)["policy_revision"]
    except HTTPException:
        return False


def _state(s, row, current):
    if row.status != "active":
        return row.status
    data = view(row)
    if data.get("decision") == "rejected":
        return "rejected"
    if not _current(s, data):
        return "expired"
    if data.get("expires_at") and datetime.fromisoformat(data["expires_at"]) <= current:
        return "expired"
    if data.get("snoozed_until") and datetime.fromisoformat(data["snoozed_until"]) > current:
        return "snoozed"
    return "pending"


def pending(s, row, current=None):
    return home.host_active(s) and _state(s, row, current or _now()) == "pending"


def blockers(s):
    """Snoozed or refused help blocks autonomous repeats, obsolete tasks do not."""
    return {view(row)["activity"] for row in s.scalars(home._rows("home_help", "active"))
            if _current(s, view(row))}


def require_current_approval(s, row):
    for item in _linked(s, row):
        if item.kind == "home_request" and _current(s, view(item)) and not pending(s, item):
            fail(409, "request_not_pending")


_CATEGORIES = {
    "system": {"accessibility_permission_required", "screen_recording_permission_required",
               "mac_execute_not_enabled", "application_outside_allowlist", "gui_unavailable",
               "source_host_not_allowed"},
    "account": {"login_required", "registration_required", "verification_required", "public_login",
                "public_verification"},
    "software": {"application_not_found", "browser_unavailable", "mac_bridge_helper_unavailable", "local_asr_not_configured",
                 "ffmpeg_unavailable", "application_launch_failed"},
    "resource": {"home_source_unavailable", "home_source_too_large", "no_new_source", "resource_low",
                 "no_media_evidence", "source_revoked", "book_extract_failed", "reader_only_format",
                 "media_extract_failed", "public_article_unavailable", "public_https_url_required"},
    "payment": {"payment_required", "subscription_required"},
}
_TITLES = {
    "system": "需要调整权限或环境", "account": "需要你协助登录", "software": "需要检查应用或组件",
    "resource": "需要补充资料或资源", "payment": "遇到了付费内容", "guidance": "需要你确认下一步",
}
_DETAILS = {
    "account": "请在后端 Mac 的官方页面登录或注册。密码、验证码只在官方页面填写。",
    "system": "请在后端 Mac 或「Fairy 的家」查看设置。卡片不会替你打开系统开关。",
    "payment": "我会停在这里，不会付款、订阅或收集支付信息。",
    "resource": "请只提供有权使用的材料。私密资料请留在原来的空间。",
    "software": "请在后端 Mac 上确认来源并自行安装。我不会自动下载或执行安装程序。",
    "guidance": "请先检查现场。结果不确定的操作不会自动重做。",
}
_OPTIONS = {
    "account": {"login": "用已有账号登录", "register": "我来注册账号"},
    "payment": {"skip": "跳过付费内容"},
}
_SELECTED = {
    "login": "请在后端 Mac 的官方页面扫码或登录，再把目标窗口留在前台。",
    "register": "请自行在官方页面注册并登录，完成后保留目标窗口在前台。",
}


def _context(s, row):
    data = view(row)
    data.setdefault("code", "other")
    task = _task(s, data)
    if task:
        original = view(task)
        data.update(operation=original["kind"], application=original.get("application", ""))
        if original.get("routine_apps") and original.get("grant_id"):
            data["routine_apps"] = True
            if original.get("practice", {}).get("lesson"):
                data["lesson"] = True
    return data


def _action(choice, label, confirm=False):
    return dict(choice=choice, label=label, confirm=confirm)


def _account_gate(data):
    return not data.get("lesson") and data.get("routine_apps") and data["code"] in (
        "login_required", "verification_required", "registration_required"
    )


def _actions(s, row, state, data, persistent, checkable):
    if state in ("snoozed", "expired", "rejected"):
        if row.status == "active" and _current(s, data):
            return [_action("reopen", "现在处理" if state == "snoozed" else "重新打开")]
        return []
    if state != "pending":
        return []
    if row.kind == "home_request" and data["code"] == "task_approval":
        actions = [_action("allow_once", "仅此一次", True)]
        if persistent:
            actions.append(_action("allow_always", "始终允许此项", True))
    elif _account_gate(data):
        actions = [_action("handled", "已处理，继续原任务", True)]
    elif checkable:
        actions = [_action("check", "已处理，请复检")]
    else:
        actions = [_action("handled", "我已核对" if data["code"] == "outcome_unknown" else "已手动处理", True)]
    return [*actions, _action("snooze", "1 小时后"), _action("reject", "拒绝", True)]


def _outcome(s, data, state):
    if state == "expired":
        return ("这张卡片已过期，重新打开后才可处理。" if _current(s, data)
                else "原任务或策略已变化，请回到任务重新检查。")
    if state == "snoozed":
        return "暂时搁置，一小时后重新列入待处理。"
    if state == "resolved" and data.get("tracking"):
        task = _task(s, data)
        if task:
            label = {
                "queued": "已排队", "running": "正在执行", "completed": "已完成", "blocked": "仍受阻",
                "failed": "执行失败", "paused": "已暂停", "unknown": "结果不确定，请核对现场",
                "cancelled": "已取消", "awaiting_approval": "等待重新授权",
            }.get(task.status, "状态已更新")
            return f"{data['outcome']}原任务{label}。"
    return data.get("outcome", "")


def material_hint(activity):
    from .home_storage import MEDIA, EXTENSIONS

    folders = "或".join(f"「{name}」" for name, kind in MEDIA.items() if kind == activity)
    kinds = "、".join(sorted(ext[1:].upper() for ext in EXTENSIONS[activity]))
    return folders, kinds


def card(s, row, current, prefs):
    from . import home_consent, home_request_checks

    data = _context(s, row)
    code, activity = data.get("code", "other"), data["activity"]
    state = _state(s, row, current)
    category = next((k for k, codes in _CATEGORIES.items() if code in codes), "guidance")
    title = f"{LABELS[activity]} · {_TITLES[category]}"
    detail = _DETAILS[category]
    message = HELP.get(code, "操作未能核实，请到「Fairy 的家」查看原因。")
    if code == "application_outside_allowlist" and activity == "video" and data.get("operation") == "discover":
        message = "没有本地视频。要搜索公开视频，需要允许 Fairy 使用 Google Chrome。"
        detail = "请在设备授权范围中核对应用启动权限和 Chrome。无需提供视频文件。"
    if code == "login_required":
        message = "我遇到了登录提示，已经停下来等你。"
    persistent = False
    checkable = home_request_checks.supported(data, prefs)
    if row.kind == "home_request" and code == "task_approval":
        category = "permission"
        title, message, detail = "操作授权", "原任务已更新。", "旧授权不适用于新的操作。"
        task = _task(s, data)
        if task:
            desc = home_consent.describe(view(task), s)
            title, message, detail = desc["title"], desc["message"], desc["detail"]
            persistent = desc["persistent"]
    elif code in home_request_checks.WINDOW and checkable:
        detail += "复检只检查目标前台窗口是否可用，无法确认账号身份。"
    elif checkable and code in ("home_source_unavailable", "no_new_source"):
        folders, kinds = material_hint(activity)
        title = f"{LABELS[activity]} · 暂无可用素材"
        message = f"生活空间的{folders}目录还没有这次可用的文件。"
        detail = f"可添加有权使用的 {kinds} 文件，再点复检。无需授权。"
        if data.get("source"):
            message = f"需要恢复{folders}目录中原任务指定的文件，其他文件无法替代。"
        elif not data.get("task_id"):
            detail += "也可以拒绝，本项将停止，直到你重新打开。"
    elif not checkable:
        detail += "手动处理只关闭求助，不自动重试原任务。"
    if data.get("routine_apps"):
        title = f"{data['application']} · {_TITLES[category]}"
        if _account_gate(data):
            detail = "请在应用的官方界面处理。不要在聊天里发送密码或验证码。完成后可继续原任务，授权已撤销时不会继续。"
    if data.get("lesson"):
        checkable = False
        detail = "空闲练习已停止。无需提供私人账号、密码或付款，不会自动重试本次操作。"
    actions = _actions(s, row, state, data, persistent, checkable)
    if data.get("expires_at") and datetime.fromisoformat(data["expires_at"]) <= current + LATER:
        actions = [a for a in actions if a["choice"] != "snooze"]
    options = _OPTIONS.get(category, {}) if state == "pending" and not data.get("option") else {}
    if category == "account" and (data.get("operation") in ("public", "explore") or code.startswith("public_")):
        title = "抖音公开页访问受限"
        detail = "公开读取与个人登录状态隔离。请勿发送密码或验证码，处理后请重新发起任务。"
        options = {}
    if home_request_checks.video_account(data):
        title = "浏览抖音 · 需要登录" if code == "public_login" else "浏览抖音 · 需要本人验证"
        message = "搜索或播放时，网站要求登录。" if code == "public_login" else "搜索或播放时，网站要求本人验证。"
        detail = ("请用 Mac 上的 Chrome 打开抖音官网，处理后把作品页留在前台。密码和验证码只在官网填写。"
                  "复检只核对作品页，24 小时内空闲时可用该浏览器浏览一次，不复制登录信息。")
        options = {}
    if options:
        actions.append(_action("select", "选择处理方式"))
    return dict(
        id=row.id, revision=row.revision, status=state, category=category,
        title=title, message=message, detail=detail, activity=activity, code=code,
        created_at=row.created_at, expires_at=data.get("expires_at"), task_id=data.get("task_id"),
        snoozed_until=data.get("snoozed_until") if state == "snoozed" else None,
        outcome=_outcome(s, data, state), actions=actions,
        options=[dict(id=k, label=v) for k, v in options.items()],
    )


def inbox(service):
    from . import home_consent

    with service.db.sessions() as s:
        if not home.host_active(s):
            return dict(items=[], pending_count=0, grants=[])
        prefs = home.check_enabled(s)
        current = _now()
        active = _requests().where(Record.status == "active")
        recent = _requests().where(Record.status != "active").limit(40)
        items = [card(s, row, current, prefs) for query in (active, recent) for row in s.scalars(query)]
        priority = {"pending": 0, "snoozed": 1}
        items.sort(key=lambda x: priority.get(x["status"], 2))
        return dict(items=items, pending_count=sum(x["status"] == "pending" for x in items),
                    grants=home_consent.grants(s))


def _validate(s, service, rid, body):
    prefs = home.check_enabled(s)
    row = service.get(s, rid)
    if row.kind not in KINDS:
        fail(404, "record_not_found")
    if row.revision != body.revision:
        fail(409, "revision_conflict")
    item = card(s, row, _now(), prefs)
    if body.choice not in {a["choice"] for a in item["actions"]}:
        fail(409, "request_not_pending")
    if body.choice == "select" and body.option not in {o["id"] for o in item["options"]}:
        fail(422, "invalid_request_option")
    return row, prefs


def _record(db, s, row, choice):
    db.emit(s, "owner", "home.request_changed", {
        "id": row.id, "revision": row.revision, "choice": choice, "status": row.status,
    })
    s.info["sync_home_views"] = True


def _checked(service, s, row, ok):
    from . import home_request_checks
    if ok and home_request_checks.video_account(view(row)):
        from . import desktop_control, home_video
        if rid := home_video.account_receipt(service.db, s, view(row)):
            home._change(row, "resolved", browser_for=rid, browser_epoch=desktop_control.require_available(s),
                         browser_until=(_now() + TTL).isoformat(),
                         outcome="已核对 Chrome 作品页。下次空闲再检查权限和桌面状态。")
            return
        ok = False
    if ok and view(row).get("operation") == "discover" and view(row)["code"] in (
            "application_outside_allowlist", "source_host_not_allowed"):
        from . import home_video
        ok = home_video.eligible(service.db, s, home.check_enabled(s), _now(), replacing=row.id)
    if not ok:
        data = view(row)
        outcome = "暂未通过复检，请检查条件后再试。"
        if data["code"] in ("no_new_source", "home_source_unavailable") and data["activity"] in ("read", "music", "video"):
            folders, _ = material_hint(data["activity"])
            outcome = f"复检后暂未在{folders}找到符合条件的文件。"
        home._change(row, "active", outcome=outcome)
        return
    task = _task(s, view(row))
    home._change(row, "resolved", outcome="所需条件已通过复检。", tracking=bool(task))
    if task:
        home_tasks.requeue(service.db, s, task)


def respond(service, rid, body, *, automatic=False):
    from . import desktop_control, home_consent, home_request_checks

    db = service.db
    choice = body.choice
    if choice == "check":
        # No external I/O under the owner writer lock. Check the same task,
        # household and policy again before accepting the read-only observation.
        with db.sessions() as s:
            row, snapshot = _validate(s, service, rid, body)
            data = _context(s, row)
            if data["code"] in home_request_checks.WINDOW or home_request_checks.video_account(data):
                data["desktop_revision"] = desktop_control.require_available(s)
            if automatic and (not snapshot.autonomous or data["code"] not in home_request_checks.AUTOMATIC):
                return None
        passed = home_request_checks.probe(service, data)
        if not passed and automatic:
            return None
    with db.tx() as s:
        row, prefs = _validate(s, service, rid, body)
        current = _now()
        if choice == "snooze":
            until = current + LATER
            expires = view(row).get("expires_at")
            if expires and datetime.fromisoformat(expires) <= until:
                fail(409, "request_expires_soon")
            home._change(row, "active", snoozed_until=until.isoformat(),
                         notice=view(row).get("notice", 0) + 1)
        elif choice == "reopen":
            home._change(row, "active", decision=None, option=None, outcome="", snoozed_until=None,
                         expires_at=(current + TTL).isoformat())
        elif row.kind == "home_request" and view(row)["code"] == "task_approval":
            task = _task(s, view(row))
            denied = choice == "reject"
            outcome = {"allow_once": "已允许这一次。", "allow_always": "已允许此项操作，可随时撤销。",
                       "reject": "已拒绝，原任务已取消。"}[choice]
            home._change(row, "rejected" if denied else "resolved", outcome=outcome, tracking=not denied)
            home_consent.decide(db, s, task, choice)
        elif choice == "reject" or body.option == "skip":
            # Retain the blocker for the scheduler. An explicit reopen or
            # successful user action can release it, the clock cannot.
            home._change(row, "active", decision="rejected", outcome="已停止这项尝试，不会再次催你。")
        elif choice == "select":
            home._change(row, "active", option=body.option, outcome=_SELECTED[body.option])
        elif choice == "handled":
            task = _task(s, view(row))
            if task and _account_gate(_context(s, row)):
                home._change(row, "resolved", outcome="你已处理，按原授权继续。", tracking=True)
                home_tasks.requeue(db, s, task)
            else:
                home._change(row, "resolved", outcome="你已手动核对，未自动复检或重做原任务。")
        elif choice == "check":
            if snapshot.revision != prefs.revision:
                fail(409, "home_preferences_changed")
            if "desktop_revision" in data:
                desktop_control.require_available(s, data["desktop_revision"])
            _checked(service, s, row, passed)
        _record(db, s, row, "auto_check" if automatic else choice)
        return card(s, row, current, prefs)


def _retire_idle_video_request(service):
    """Only a matching autonomous receipt can supersede a legacy empty-shelf prompt."""
    from . import home_video
    with service.db.tx() as s:
        if not home.host_active(s):
            return
        current = _now()
        for row in s.scalars(home._rows("home_help", "active")):
            data = view(row)
            if (data["activity"] != "video" or data["code"] != "home_source_unavailable"
                    or any(data.get(k) for k in ("task_id", "source", "application", "operation", "decision", "option"))
                    or _state(s, row, current) not in ("pending", "expired")):
                continue
            previous = s.scalar(home._rows("home_activity").where(
                Record.created_at <= row.created_at, initiative.DATA["activity"].astext == "video").limit(1))
            if not previous:
                continue
            receipt = view(previous)
            if (not receipt.get("autonomous") or receipt.get("source") or previous.status != "blocked"
                    or receipt.get("action") not in ("explore", "start")
                    or receipt.get("verification") != data["code"]
                    or receipt.get("resource_plan")
                    or abs((datetime.fromisoformat(receipt.get("finished_at") or previous.created_at)
                            - datetime.fromisoformat(row.created_at)).total_seconds()) > 3):
                continue
            if home_video.eligible(service.db, s, home.check_enabled(s), current, replacing=row.id):
                home._change(row, "resolved", outcome="旧的本地素材请求已撤下。下次自主选片会先检查可用的公开来源。")
                _record(service.db, s, row, "auto_check")
            return


def check_due(service):
    """At most one local precondition per worker cycle. No foreground access."""
    from . import home_request_checks

    _retire_idle_video_request(service)
    with service.db.sessions() as s:
        current = _now()
        candidates = [
            (row.id, row.revision) for row in s.scalars(home._rows("home_help", "active"))
            if view(row).get("code") in home_request_checks.AUTOMATIC and pending(s, row, current)
        ]
    if not candidates:
        return
    index = getattr(service, "_help_cursor", 0)
    rid, revision = candidates[index % len(candidates)]
    service._help_cursor = index + 1
    try:
        respond(service, rid, HelpDecision(revision=revision, choice="check"), automatic=True)
    except HTTPException:
        # Changed, stopped or resolved while taking the snapshot.
        return


def public_gate(db, code):
    """An isolated reader cannot use credentials from the owner's regular browser."""
    with db.tx() as s:
        prefs, _ = home.preferences(s)
        if not home.host_active(s) or "douyin" not in prefs.activities:
            return
        for row in s.scalars(home._rows("home_request", "active")):
            if view(row).get("operation") == "public" and view(row)["code"] == code:
                return
        _new(db, s, "home_request", "douyin", code, operation="public")
