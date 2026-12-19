"""Idle lessons share the owner's desktop lease, application grant and local safeguards."""

from datetime import datetime, timedelta

from . import (
    desktop_control,
    home,
    home_consent,
    home_tasks,
    initiative,
    live_priority,
    practice_lab,
    resource_plan,
    software_engine,
    software_skills,
    world,
)
from .service import fail
from .store import Record, view

KIND = "software_study"
DAILY = 2
REVIEW = timedelta(days=7)
PHASES = {
    "explore": "还没有验证过这个操作",
    "verify": "换一份样本，复验上次的方法",
    "transfer": "试用别的软件已验证过的方法",
    "review": "定期检查方法是否仍然有效",
    "repair": "原方法已失效，重新寻找入口",
    "need": "近期有相关任务需要这项能力",
}
GATES = {
    "login_required",
    "registration_required",
    "verification_required",
    "payment_required",
    "subscription_required",
    "unsafe_focus",
    "outcome_unknown",
    "accessibility_permission_required",
    "screen_recording_permission_required",
}


def settings(s):
    row = s.scalar(home._rows(KIND, "active").limit(1))
    return view(row) if row else {"revision": 0, "enabled": True, "excluded": []}


def configure(db, s, revision, enabled, *, exclude=None, minutes=None):
    home.check_enabled(s)
    previous = settings(s)
    if previous["revision"] != revision:
        fail(409, "revision_conflict")
    excluded = set(previous["excluded"])
    if exclude:
        excluded.add(exclude)
    values = {"enabled": enabled, "excluded": sorted(excluded)}
    if minutes is not None:
        values["minutes"] = minutes
    if revision:
        row = s.get(Record, previous["id"])
        home._change(row, "active", **values)
    else:
        row = db.add(s, "owner", KIND, values)
    db.emit(s, "owner", "home.study_changed", {"revision": row.revision})
    return {
        "revision": row.revision,
        "enabled": enabled,
        **({"minutes": minutes} if minutes is not None else {}),
    }


def policy(s, prefs, state):
    if not state["enabled"]:
        return "已暂停空闲学习"
    if not prefs or not (
        prefs.autonomous
        and prefs.desktop_enabled
        and "desktop" in prefs.activities
        and prefs.interests.get("desktop", 3)
        and software_skills.learning(s, prefs)
    ):
        return "需开启自主活动、操作应用和自动学习"
    if not home_consent._enabled(s) or not home_consent._routine(s):
        return "缺少本机日常操作授权"
    if desktop_control.state(s)[0]:
        return "已让出 Mac"


def occupied(s, now):
    prefs = {**initiative._prefs(s), "enabled": True}
    return (
        initiative._quiet_window(prefs, now)
        or not initiative._locale_allowed(prefs, now, s)
        or initiative._occupied(s, now)
        or s.scalar(
            home_tasks._tasks()
            .where(
                Record.status == "queued",
                initiative.DATA["due_at"].astext
                <= (now + timedelta(minutes=2)).isoformat(timespec="microseconds"),
            )
            .limit(1)
        )
        is not None
    )


def account(s, prefs, now):
    day = now.astimezone(initiative.ZONE).date()
    history = home._automatic_history(s, practice=True)
    today = [
        x
        for x in history
        if datetime.fromisoformat(x["created_at"]).astimezone(initiative.ZONE).date() == day
    ]
    used = sum(x["activity"] == "desktop" for x in today)
    limit = DAILY if prefs.daily_limit else 0
    wait = None
    from . import lab_study

    if lab_study.running(s, now):
        wait = "等待隔离练习释放资源"
    elif used >= limit:
        wait = "已达到今日本机练习上限"
    elif history and now - datetime.fromisoformat(history[0]["created_at"]) < timedelta(
        minutes=prefs.interval_minutes
    ):
        wait = "等待下一次自主活动间隔"
    elif occupied(s, now):
        wait = "正在让出时间给你或其他任务"
    return used, limit, wait


def _lessons(s):
    return [
        view(r)
        for r in s.scalars(
            home._rows("home_task")
            .where(initiative.DATA["practice"]["lesson"].astext.is_not(None))
            .limit(128)
        )
    ]


NOTES = {
    "desktop_interrupted": "已让出 Mac",
    "desktop_busy": "应用正在使用",
    "skill_ambiguous": "有多个候选控件",
    "skill_unverified": "没有足够的完成证据",
    "focus_mismatch": "前台窗口变化",
    "login_required": "需要登录",
    "payment_required": "需要付款",
    "verification_required": "需要本人验证",
    "accessibility_permission_required": "需要辅助功能权限",
    "unsafe_focus": "需要核对界面",
    "outcome_unknown": "未重试",
    "consent_revoked": "授权已撤回",
}


def _entry(t):
    spec = t["practice"]
    result = {
        "completed": "已核实",
        "blocked": "已停止",
        "unknown": "结果不确定",
        "cancelled": "已中断",
        "paused": "已暂停",
        "running": "练习中",
        "queued": "排队中",
    }
    return {
        "application": t["application"],
        "goal": software_engine.GOALS[spec["goal"]],
        "phase": spec["lesson"]["phase"],
        "at": t["created_at"],
        "result": result.get(t["status"], "未验证"),
        "code": t["code"],
        "explanation": NOTES.get(t["code"]),
    }


def _rank(s, prefs, now, state, lessons, applications, snapshot):
    from .home_requests import _current

    stamp = resource_plan.context(s, prefs)
    skills = {}
    donors = set()
    for row in s.scalars(home._rows(software_skills.KIND, "active")):
        v = view(row)
        if v.get("training"):
            skills[v["application"], v["goal"]] = v
            if (
                not v.get("donor")
                and v["evidence"] >= 2
                and software_skills.supported(s, v, stamp, lookup=snapshot.get)
                and v["identity"] == snapshot.get(v["application"])
            ):
                donors.add(v["goal"])
    blocked = set()
    for row in s.scalars(home_tasks._tasks().where(Record.status == "awaiting_approval")):
        pending = view(row)
        if pending.get("desktop"):
            blocked.add(pending.get("application", ""))
    for row in s.scalars(home._rows("home_help", "active")):
        data = view(row)
        if data.get("activity") == "desktop" and _current(s, data):
            task = s.get(Record, data["task_id"]) if data.get("task_id") else None
            blocked.add(view(task)["application"] if task else data.get("application", ""))
    recent = [
        view(r)
        for r in s.scalars(
            home._rows("home_task").where(initiative.DATA["practice"].astext.is_not(None)).limit(64)
        )
    ]
    needs = {
        (x["application"], x["practice"]["goal"])
        for x in recent
        if not x["practice"].get("lesson") and x["status"] in ("completed", "blocked", "failed")
    }
    plans = []
    inventory = []
    for app in applications:
        name = app["name"]
        mode = practice_lab.profile(app)
        last = next((t for t in lessons if t["application"] == name), None)
        if not mode:
            status, detail = "unavailable", "未核实独立练习环境"
        elif name in blocked or "" in blocked:
            status, detail = "blocked", "有待处理的授权或求助"
        elif last and (
            last["status"] in ("unknown", "running", "queued", "paused")
            or last["code"] in GATES
            and last["status"] != "completed"
        ):
            status, detail = "blocked", NOTES.get(last["code"], "请核对上次练习状态")
        elif not practice_lab.signature_ok(app, preview=True):
            status, detail = "blocked", "暂时无法核实应用签名"
        elif practice_lab.occupied(app):
            status, detail = "busy", "应用正在使用，等待空闲"
        else:
            status, detail = "ready", "可使用临时资料"
        inventory.append({"application": name, "state": status, "detail": detail})
        if status != "ready":
            continue
        for goal in practice_lab.goals(mode):
            key = name, goal
            if name + "/" + goal in state["excluded"]:
                continue
            prior = next(
                (t for t in lessons if t["application"] == name and t["practice"]["goal"] == goal), None
            )
            if (
                prior
                and prior["status"] != "completed"
                and now - datetime.fromisoformat(prior["created_at"]) < timedelta(days=1)
            ):
                continue
            skill = skills.get(key)
            if skill:
                if skill["identity"] != snapshot.get(name) or not software_skills.supported(
                    s, skill, stamp, lookup=snapshot.get
                ):
                    phase, priority = "repair", 6
                elif skill["evidence"] < 2:
                    phase, priority = "verify", 7
                elif now - datetime.fromisoformat(skill["updated"]) >= REVIEW:
                    phase, priority = "review", 5
                else:
                    continue
            elif key in needs:
                phase, priority = "need", 4
            elif goal in donors:
                phase, priority = "transfer", 3
            else:
                phase, priority = "explore", 2
            plans.append((priority, prior["created_at"] if prior else "", name, goal, phase, mode))

    # A backlog of expiring skills must not consume every future slot.
    # Verification belongs to the same lesson as the preceding first attempt.
    maintenance = {"review", "repair"}
    previous = next(
        (t["practice"]["lesson"]["phase"] for t in lessons if t["practice"]["lesson"]["phase"] != "verify"),
        None,
    )

    def order(plan):
        priority, attempted, name, _, phase, _ = plan
        defer = previous in maintenance and phase in maintenance
        return defer, -priority, attempted, name.casefold()

    plans.sort(key=order)
    return inventory, plans


def report(s, prefs, items, apps, snapshot):
    state = settings(s)
    reason = policy(s, prefs, state)
    lessons = _lessons(s)
    now = world.clock()
    used, limit, wait = account(s, prefs, now) if prefs else (0, 0, None)
    inventory, plans = ([], []) if reason else _rank(s, prefs, now, state, lessons, apps, snapshot)
    ready = sum(a["state"] == "ready" for a in inventory)
    from . import lab_study

    lab = lab_study.report(s, prefs, apps, state, now, reason, inventory)
    return {
        "lab": lab,
        "inventory": inventory,
        "revision": state["revision"],
        "enabled": state["enabled"],
        "eligible": not reason,
        "ready": ready,
        "used": used,
        "limit": limit,
        "verified": sum(i.get("training", False) and i["level"] == "verified" for i in items),
        "reason": reason
        or wait
        or (
            "等待 Mac 空闲，再核对练习条件"
            if plans
            else ("等待复习或解除阻碍" if ready else "暂无可隔离的练习环境")
        ),
        "plans": [
            {
                "application": name,
                "goal": software_engine.GOALS[goal],
                "phase": phase,
                "reason": PHASES[phase],
            }
            for _, _, name, goal, phase, _ in plans[:3]
        ],
        "recent": [_entry(t) for t in lessons[:6]],
    }


def require_current(s, task):
    info = task["practice"]["lesson"]
    prefs = home.check_enabled(s)
    state = settings(s)
    now = world.clock()
    if (
        state["revision"] != info["revision"]
        or policy(s, prefs, state)
        or not resource_plan.current(s, prefs, info["plan"])
        or occupied(s, now)
    ):
        fail(409, "desktop_interrupted")


def offer(service, s, now):
    """Caller holds the owner lock. Reserve and claim a single lesson in that same transaction."""
    prefs = home.check_enabled(s)
    state = settings(s)
    if (
        policy(s, prefs, state)
        or account(s, prefs, now)[2]
        or s.scalar(home._rows("home_activity", "running").limit(1))
    ):
        return None
    lessons = _lessons(s)
    apps = software_skills.choices(s)
    _, plans = _rank(s, prefs, now, state, lessons, apps, software_skills.identities(apps))
    if not plans:
        return None
    _, _, name, goal, phase, mode = plans[0]
    sample = practice_lab.sample()
    if any(t["practice"]["subject"] == sample for t in lessons):
        return None
    request = software_skills.SoftwarePractice(application=name, goal=goal, subject=sample)
    plan = resource_plan.observation(s, prefs, goal, name, [phase])
    lesson = {"phase": phase, "revision": state["revision"], "profile": mode, "plan": plan}
    task = software_skills.enqueue(service.db, s, request, typed=False, lesson=lesson)
    row = s.get(Record, task["id"])
    if not view(row).get("routine_apps"):
        fail(409, "consent_revoked")
    row.created_at = now.isoformat()
    return row


def tick(service, current):
    now = current or world.clock()
    with service.db.sessions() as s:
        prefs = home.check_enabled(s)
        if policy(s, prefs, settings(s)):
            return None
    from . import lab_study

    if result := lab_study.tick(service, now):
        return result
    with service.db.sessions() as s:
        if account(s, prefs, now)[2]:
            return None
    if live_priority.busy(service.db, include_load=True) or not home.desktop_idle():
        return None
    return home_tasks.tick(service, current=now, idle_lesson=True)
