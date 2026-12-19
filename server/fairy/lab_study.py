"""An offline guest has a separate budget and receipts. No host task can replay them."""

import math
import secrets
import subprocess
import time
from datetime import datetime, timedelta
from hashlib import sha256

from fastapi import HTTPException

from . import (
    desktop_control,
    home,
    home_consent,
    home_tasks,
    initiative,
    live_priority,
    lab_supply,
    lab_environment,
    mac_bridge,
    practice_lab,
    resource_plan,
    software_skills,
    world,
)
from . import lab_course as course
from . import lab_runtime as runtime
from . import skill_growth as growth
from .service import fail
from .store import Record, view

KIND = "lab_exercise"
LEASE = 240
RETAIN = timedelta(days=30)
COOL = timedelta(minutes=10)
LIMIT = 120


def since(row, now):
    return now - datetime.fromisoformat(row["created_at"])


def scope(s, prefs):
    grant = home_consent._routine(s)
    return resource_plan.context(s, prefs) + [grant.id if grant else None, home_consent._enabled(s)]


def balance(history, now, minutes):
    today = now.astimezone(initiative.ZONE).date()
    used = sum(
        v["seconds"]
        for v in history
        if datetime.fromisoformat(v["created_at"]).astimezone(initiative.ZONE).date() == today
    )
    reason = None
    if any(r["status"] == "running" and since(r, now) < timedelta(seconds=LEASE) for r in history):
        reason = "正在隔离练习"
    elif not minutes:
        reason = "已关闭虚拟机练习"
    elif used + LEASE > minutes * 60:
        reason = "今日剩余时间不足以安全完成一轮"
    elif history and since(history[0], now) < COOL:
        reason = "等待练习间隔"
    return used, reason


def history(s):
    return [view(r) for r in s.scalars(home._rows(KIND).limit(512))]


def identity(app, entry):
    return [mac_bridge.bundle_identity(app), entry["version"], entry.get("baseline", "")]


def blocklist(s):
    from .home_requests import _current

    blocked = {
        view(r).get("application", "")
        for r in s.scalars(home_tasks._tasks().where(Record.status == "awaiting_approval"))
        if view(r).get("desktop")
    }
    for row in s.scalars(home._rows("home_help", "active")):
        info = view(row)
        if info.get("activity") == "desktop" and _current(s, info):
            task = s.get(Record, info["task_id"]) if info.get("task_id") else None
            blocked.add(view(task).get("application", "") if task else "")
    return blocked


def signed_apps(apps, entries):
    accepted = {}
    for app in apps:
        if app["bundle_id"] not in entries:
            continue
        before = mac_bridge.bundle_identity(app)
        if before and practice_lab.signature_ok(app, preview=True):
            accepted[app["bundle_path"]] = before
    return accepted


HOLD = {"permission", "dialog", "unknown", "ambiguous", "expired", "install", "clock", "source"}


def pauses(rows, targets, stamp):
    # An app-wide gate must also stop sibling formats. Never infer a grant from a prior run.
    stops = {}
    seen = set()
    for r in rows:
        name = r["application"]
        if name in seen or name not in targets or r["identity"] != targets[name][2] or r["scope_key"] != stamp:
            continue
        seen.add(name)
        if r["status"] == "blocked" and r.get("reason") in HOLD:
            stops[name] = r
    return stops


def plan(s, prefs, apps, rows, now, state, entries, *, signed=None):
    if signed is None:
        signed = signed_apps(apps, entries)
    stamp = scope(s, prefs)
    halted = blocklist(s)
    targets = {}
    for app in apps:
        entry = entries.get(app["bundle_id"])
        if (
            not entry
            or not entry["types"]
            or "" in halted
            or app["name"] in halted
            or app["bundle_path"] not in signed
            or signed[app["bundle_path"]] != mac_bridge.bundle_identity(app)
        ):
            continue
        targets[app["name"]] = (app, entry, identity(app, entry))
    holds = pauses(rows, targets, stamp)
    latest = {}
    for row in rows:
        if row["status"] != "forgotten":
            latest.setdefault((row["application"], row["format"], row["objective"]), row)

    by_id = {row["id"]: row for row in rows}

    def valid(r):
        target = targets.get(r["application"])
        return bool(
            target
            and r["application"] not in holds
            and r["identity"] == target[2]
            and r["scope_key"] == stamp
            and r["status"] == "completed"
            and timedelta(0) <= since(r, now) < RETAIN
        )

    def current(r):
        if not valid(r):
            return False
        if not r.get("donor"):
            return True
        source = by_id.get(r["donor"])
        if not source or source.get("donor") or not valid(source):
            return False
        recent = latest.get((source["application"], source["format"], source["objective"]))
        return bool(recent and valid(recent) and recent["evidence"] >= 2)

    donors = {}
    for (_, fmt, obj), record in latest.items():
        if current(record) and record["evidence"] >= 2 and not record.get("donor"):
            donors.setdefault((fmt, obj), record)
    offers = []
    for name, (app, entry, proof) in targets.items():
        if name in holds:
            continue
        for fmt in entry["types"]:
            if fmt not in course.FORMATS:
                continue
            first = latest.get((name, fmt, "capture"))
            objectives = ["capture"]
            if (
                fmt == "txt"
                and first
                and current(first)
                and first["evidence"] >= 2
                and first.get("editable")
            ):
                objectives.append("restore")
            for objective in objectives:
                key = (name, fmt, objective)
                if "/".join(key) in state["excluded"]:
                    continue
                prev = latest.get(key)
                donor = donors.get((fmt, objective))
                source = None
                if prev and current(prev):
                    if prev["evidence"] < 2:
                        phase, priority = "verify", 0
                    elif since(prev, now) >= growth.REVIEW:
                        phase, priority = "review", 1
                    else:
                        continue
                    source = prev
                elif prev:
                    if (prev["status"] not in ("completed", "corrected", "retry")
                            and prev["identity"] == proof and prev["scope_key"] == stamp
                            and since(prev, now) < timedelta(hours=12)):
                        continue
                    phase, priority = "repair", 2
                elif donor and donor["application"] != name:
                    phase, priority = "transfer", 3
                    source = donor
                elif objective == "restore":
                    phase, priority = "extend", 5
                    source = first
                else:
                    phase, priority = "explore", 4
                if rows and phase in ("review", "repair") and rows[0]["phase"] in ("review", "repair"):
                    priority += 5
                offers.append(
                    (
                        priority,
                        dict(
                            application=name,
                            app=app["bundle_id"],
                            environment="mirror" if entry.get("mirror") else "package" if entry.get("package") else "guest",
                            identity=proof,
                            format=fmt,
                            objective=objective,
                            phase=phase,
                            scope_key=stamp,
                            prior=source["method"] if source else [],
                            source=source["id"] if source else None,
                        ),
                    )
                )
    offers.sort(key=lambda pair: pair[0])
    return targets, [j for _, j in offers], list(latest.values()), current


def public(row):
    return dict(
        application=row["application"],
        goal=course.title(row["format"], row["objective"]),
        phase=row["phase"],
        reason=course.PHASES[row["phase"]],
    )


def running(s, now):
    row = s.scalar(home._rows(KIND, "running").limit(1))
    return bool(row and since(view(row), now) < timedelta(seconds=LEASE))


def report(s, prefs, apps, state, now, reason, inventory):
    rows = history(s)
    minutes = state.get("minutes", LIMIT)
    used, wait = balance(rows, now, minutes)
    entries = lab_environment.include(lab_supply.expand(runtime.inventory()), apps)
    targets, offers, latest, current = (
        plan(s, prefs, apps, rows, now, state, entries) if not reason and entries else ({}, [], [], None)
    )
    holds = pauses(rows, targets, scope(s, prefs)) if targets else {}
    preparing = {}
    help_items = [
        dict(id=r["id"], revision=r["revision"], application=name, code=r["reason"],
             detail=course.REASONS[r["reason"]], dismissed=bool(r.get("dismissed")))
        for name, r in holds.items()
    ]
    for name, (_, entry, proof) in targets.items():
        if entry.get("package") or entry.get("mirror"):
            last = next((r for r in rows if r["application"] == name and r["identity"] == proof), None)
            preparing[name] = course.REASONS.get((last or {}).get("reason"),
                "已在副本验证，下次重新构建" if last and last["status"] == "completed" else "待在独立副本安装核验")
    for item in inventory:
        target = targets.get(item["application"])
        route, why_route = lab_environment.explain(item, target[1] if target else None, holds.get(item["application"]))
        item.update(route=route, next_step=why_route)
        if item["application"] in holds:
            item["lab"] = why_route
        elif target:
            kinds = "、".join(course.FORMATS[t] for t in target[1]["types"] if t in course.FORMATS)
            item["lab"] = preparing.get(item["application"], "独立虚拟机可练习") + " · " + kinds
        elif entries:
            item["lab"] = (
                "虚拟机缺少已核实的对应应用或格式" if item["state"] == "unavailable" else "虚拟机条件待核实"
            )
    skills = []
    for row in latest:
        if row["status"] != "completed":
            continue
        valid = current(row)
        skills.append(
            dict(
                **public(row),
                id=row["id"],
                revision=row["revision"],
                steps=[course.ACTIONS[op] for op in row["method"]],
                evidence=row["evidence"] if valid else 0,
                level="recheck" if not valid else "verified" if row["evidence"] >= 2 else "candidate",
                repaired=row["repaired"],
                reused=row["reused"],
            )
        )
    recent = [
        {
            **public(row),
            "status": row["status"],
            "repaired": row.get("repaired", False),
            "detail": course.REASONS.get(
                row.get("reason"), "回读相符" if row["status"] == "completed" else "核验中"
            ),
        }
        for row in rows
        if row["status"] not in ("forgotten", "corrected")
    ][:6]
    why = (
        reason
        or wait
        or ("尚未准备独立虚拟 Mac" if not entries else "等待资源空闲" if offers else "暂无可用课程")
    )
    return dict(
        minutes=minutes,
        seconds=used,
        assistance=help_items,
        coverage={key:sum(item.get("route")==key for item in inventory)
                  for key in ("profile", "guest", "mirror", "package", "waiting", "unavailable")},
        ready=len(targets.keys() - preparing.keys() - holds.keys()),
        applications=sorted(targets.keys() - preparing.keys() - holds.keys()),
        preparing=[name + " · " + preparing[name] for name in sorted(preparing)],
        verified=sum(r["level"] == "verified" for r in skills),
        reason=why,
        skills=skills,
        plans=[public(o) for o in offers[:3]],
        recent=recent,
    )


def admitted(s, prefs, state, now):
    return (
        not growth.policy(s, prefs, state)
        and not growth.occupied(s, now)
        and not home_tasks.busy(s, now)
        and not s.scalar(home._rows("home_activity", "running").limit(1))
    )


def claim(service, now, entries):
    # System signature checks can take seconds. Never hold the writer lock for them.
    with service.db.sessions() as s:
        prefs = home.check_enabled(s)
        state = growth.settings(s)
        if not admitted(s, prefs, state, now) or balance(history(s), now, state.get("minutes", LIMIT))[1]:
            return
        candidates = software_skills.choices(s)
    entries = lab_environment.include(entries, candidates)
    signed = signed_apps(candidates, entries)
    if not signed or live_priority.busy(service.db, include_load=True):
        return
    with service.db.tx() as s:
        prefs = home.check_enabled(s)
        state = growth.settings(s)
        if not admitted(s, prefs, state, now):
            return
        rows = history(s)
        if balance(rows, now, state.get("minutes", LIMIT))[1]:
            return
        for job in rows:
            if job["status"] == "running":
                home._change(s.get(Record, job["id"]), "blocked", reason="expired")
                job.update(status="blocked", reason="expired")
        apps = software_skills.choices(s)
        _, offers, _, _ = plan(s, prefs, apps, rows, now, state, entries, signed=signed)
        if not offers:
            return
        chosen = offers[0]
        sample = secrets.token_hex(16)
        fingerprint = sha256(sample.encode()).hexdigest()
        if any(item["fingerprint"] == fingerprint for item in rows):
            return
        decision = resource_plan.observation(
            s, prefs, "software_lab", "offline_vm", [], bool(chosen["source"])
        )
        row = service.db.add(
            s,
            "owner",
            KIND,
            dict(
                **chosen,
                seconds=LEASE,
                revision_key=state["revision"],
                desktop=desktop_control.state(s)[1],
                fingerprint=fingerprint,
                plan=decision,
            ),
            "running",
        )
        row.created_at = now.isoformat()
        return dict(**view(row), sample=sample)


def live(s, job):
    if job.get("environment") == "mirror" and not lab_environment.enabled():
        raise course.Stopped("guard")
    if job["identity"][1].startswith("pkg-"):
        lab_supply.check_source(job)
    prefs = home.check_enabled(s)
    state = growth.settings(s)
    now = world.clock()
    row = s.get(Record, job["id"])
    if (
        not row
        or row.status != "running"
        or not admitted(s, prefs, state, now)
        or state["revision"] != job["revision_key"]
        or scope(s, prefs) != job["scope_key"]
        or not resource_plan.current(s, prefs, job["plan"])
        or since(job, now) >= timedelta(seconds=LEASE)
        or desktop_control.state(s)[1] != job["desktop"]
        or blocklist(s).intersection({"", job["application"]})
        or mac_bridge.launch_identity(job["application"]) != job["identity"][0]
    ):
        raise course.Stopped("guard")


def publish(service, job, spent, outcome, reason):
    with service.db.tx() as s:
        row = s.get(Record, job["id"])
        if row.status != "running":
            return
        if not reason:
            try:
                live(s, job)
            except (course.Stopped, HTTPException):
                reason = "guard"
        if reason:
            home._change(row, "blocked", seconds=spent, reason=reason)
        else:
            prior = view(s.get(Record, job["source"])) if job["source"] else None
            same = (
                prior
                and prior["status"] == "completed"
                and prior["application"] == job["application"]
                and prior["objective"] == job["objective"]
                and prior["method"] == outcome["method"]
                and prior["fingerprint"] != job["fingerprint"]
            )
            evidence = prior["evidence"] + 1 if same else 1
            donor = prior["id"] if job["phase"] == "transfer" else prior.get("donor") if same else None
            now = world.clock()
            home._change(
                row,
                "completed",
                **outcome,
                seconds=spent,
                evidence=evidence,
                donor=donor,
                observed=world.qualifiers(
                    row.id, now.isoformat(), (now + RETAIN).isoformat(), "observation"
                ),
            )
        service.db.emit(s, "owner", "home.lab_changed", dict(id=row.id, status=row.status))
        return dict(id=row.id, status=row.status, activity="desktop", training=True)


def tick(service, now):
    entries = lab_supply.expand(runtime.inventory())
    if not entries or not runtime.available() or live_priority.busy(service.db, include_load=True):
        return
    job = claim(service, now, entries)
    if not job:
        return
    start = time.monotonic()

    def guard():
        if (
            time.monotonic() - start > LEASE - 8
            or live_priority.busy(service.db, include_load=True)
            or not runtime.available(active=True)
        ):
            raise course.Stopped("guard")
        with service.db.sessions() as s:
            live(s, job)

    result = reason = None
    try:
        guard()
        with service.db.sessions() as s:
            app = next(
                (
                    a
                    for a in software_skills.choices(s)
                    if a["name"] == job["application"]
                    and mac_bridge.bundle_identity(a) == job["identity"][0]
                ),
                None,
            )
        if not app or not practice_lab.signature_ok(app):
            raise course.Stopped("guard")
        guard()
        with runtime.session(job, guard) as surface:
            result = course.solve(
                surface, job["objective"], job["sample"], job["prior"], guard,
                probe_edit=job["format"] == "txt",
            )
        guard()
    except course.Stopped as exc:
        reason = exc.code
    except (HTTPException, OSError, ValueError, TimeoutError, RecursionError, subprocess.SubprocessError):
        reason = "guard"
    return publish(service, job, min(LEASE, max(1, math.ceil(time.monotonic() - start))), result, reason)


def manage(db, s, rid, op, revision):
    """Invalidate earlier attempts at the same task and every dependent transfer."""
    row = s.get(Record, rid)
    if not row or row.scope != "owner" or row.kind != KIND:
        fail(404, "skill_not_found")
    rows = list(s.scalars(home._rows(KIND)))
    entries = [view(v) for v in rows]

    def key(v):
        return (v["application"], v["format"], v["objective"])

    if op in ("retry","dismiss"):
        prefs = home.check_enabled(s)
        r = view(row)
        if (row.revision != revision or row.status != "blocked" or r.get("reason") not in HOLD
                or scope(s, prefs) != r["scope_key"] or
                next((x["id"] for x in entries if x["application"] == r["application"]
                      and x["identity"] == r["identity"] and x["scope_key"] == r["scope_key"]), None) != rid):
            fail(409, "revision_conflict")
        # A recheck only schedules a fresh, isolated sample. No approval is written.
        home._change(row, "retry" if op == "retry" else "blocked", dismissed=op == "dismiss")
        db.emit(s, "owner", "home.lab_changed", dict(id=row.id, status=row.status))
        return {"ok": True}
    selected = key(view(row))
    latest = next((v for v in entries if key(v) == selected), None)
    if row.status != "completed" or revision != row.revision or not latest or latest["id"] != rid:
        fail(409, "revision_conflict")
    affected = {v["id"] for v in entries if key(v) == selected}
    for v in reversed(entries):
        if v.get("source") in affected or v.get("donor") in affected:
            affected.add(v["id"])
    state = growth.settings(s)
    for item in rows:
        if item.id in affected:
            status = "corrected" if op == "correct" and item.id == rid else "forgotten"
            home._change(
                item,
                status,
                method=[],
                prior=[],
                evidence=0,
                donor=None,
                source=None,
                observed=None,
                reason=None,
                plan=None,
            )
    growth.configure(
        db, s, state["revision"], state["enabled"], exclude="/".join(selected) if op == "forget" else None
    )
    return {"ok": True}
