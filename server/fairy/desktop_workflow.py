"""Owner-only, one-shot workflows. Resolve names locally, never accept executable paths."""
import re
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psutil

from . import desktop_control, home, home_tasks, mac_bridge, practice_lab, software_engine as engine, software_skills as skills
from . import desktop_documents, document_roles, resource_plan
from .document_roles import MAX_TARGETS
from .service import fail
from .store import Record, view

_VERBS = {"搜索": "find", "查找": "find", "检索": "find", "核对": "verify", "确认是否显示": "verify"}
_VERBS.update({"进入栏目":"navigate", "调整窗口复核并恢复": "layout", "缩小窗口核对后恢复": "layout"})
_LABEL = {"navigate":"进入栏目", "find":"搜索", "verify":"只读核对", "layout":"缩窄窗口复核并恢复宽度"}
_CLAUSE = (r"(?:(?:使用|用|打开)\s*(.{1,90}?)|(?:在|到)\s*(.{1,90}?)\s*(?:里|中))"
           r"\s*,?\s*(分别|各自)?\s*(" + "|".join(_VERBS) + r")\s*(.+)")
_NEXT = r"\s*,?\s*(?:然后再?|接着|最后再?|再)\s*(?=用|使用|打开|在|到|自己选|自行选)"
_JOIN = r"\s*(?:和|与|以及|、)\s*"
_REFERENCE = r"(?:同一(?:个)?|相同)(?:的)?(?:关键词|关键字|搜索词|词|文字|内容)"
_QUOTED = r"(?:「[^「」《》]+」|《[^「」《》]+》)"


def valid_term(term):
    return (engine.subject_ok(term) and not engine.RISK.search(engine.norm(term))
            and not re.search(r"[,;!?、]|然后|接着|再帮我|并且|并帮我", term))


def _terms(subject, count, distribute, previous):
    """Map literal user text to receivers. Never forward a window's contents."""
    subject = subject.strip()
    if re.fullmatch(_REFERENCE, subject):
        # A reference can only resolve to a single unambiguous prior clause.
        if not previous or len(set(previous)) != 1:
            return
        terms = [previous[0]] * count
    elif distribute and count > 1 and re.fullmatch(rf"{_QUOTED}(?:{_JOIN}{_QUOTED})+", subject):
        terms = [v[1:-1].strip() for v in re.findall(_QUOTED, subject)]
    else:
        if re.fullmatch(_QUOTED, subject):
            subject = subject[1:-1].strip()
        elif (re.search("[「」《》]", subject) or
              (count > 1 and distribute and re.fullmatch(rf".+{_JOIN}.+", subject))):
            return
        terms = [subject] * count
    if len(terms) == count and all(valid_term(t) for t in terms):
        return terms


def compound_name(name):
    # A rejected compound command must not fall through as a single app
    # with the entire target list treated as its name.
    return bool(name and (name.rstrip().endswith(("分别", "各自")) or
                          re.fullmatch(rf".+{_JOIN}.+", name.strip())))


def parse(raw):
    match = re.fullmatch(r"(?:请)?(?:帮我|给我)?在\s*(?:后端)?Mac(?:\s*mini)?\s*上?\s*(?:先|分别)?(.+)", raw, re.I)
    if not match:
        return
    role = document_roles.ROLE
    auto = re.fullmatch(
        r"(?:自己|自行)(?:选择|选)\s*([两二三四234])\s*[款个](?:应用|软件)"
        r"\s*,?\s*(分别|各自)?(" + "|".join(_VERBS) + r")\s*(.+)", match[1])
    if auto:
        number, distribute, verb, subject = auto.groups()
        count = int(number.translate(str.maketrans("两二三四", "2234")))
        if count <= MAX_TARGETS and (terms := _terms(subject, count, distribute, None)):
            return tuple(("", _VERBS[verb], term) for term in terms)
        return
    parts = re.split(_NEXT, match[1])
    if len(parts)>MAX_TARGETS:
        return
    targets = []
    previous = None
    for part in parts:
        chosen = re.match(r"(?:自己|自行)(?:选择|选)\s*", part)
        clause = re.fullmatch(_CLAUSE, "用" + part[chosen.end():] if chosen else part)
        if not clause:
            return
        names, location, distribute, verb, subject = clause.groups()
        slots = re.split(_JOIN, (names or location).strip())
        if len(targets) + len(slots) > MAX_TARGETS:
            return
        previous = _terms(subject, len(slots), distribute, previous)
        if not previous:
            return
        for name, subject in zip(slots, previous, strict=True):
            if re.fullmatch(role, name):
                name = re.sub(r"\s+", "", name).lower()
            elif chosen or not re.fullmatch(skills.APP_NAME, name) or len(name)>90:
                return
            targets.append((name, _VERBS[verb], subject))
    if len(targets) == 1 and chosen and targets[0][1] in ("find", "navigate"):
        return tuple(targets)
    if 2 <= len(targets) <= MAX_TARGETS and len({engine.norm(t[0]) for t in targets}) == len(targets):
        return tuple(targets)


def labels(steps):
    # Public progress must never contain the query or UI content.
    return [_LABEL[step["goal"]] + " · " + step["application"] for step in steps] + [
        "切回复核 · " + step["application"] for step in steps
    ]


def describe(steps):
    prefix = ("共享文件「" + steps[0]["source"]["name"] + "」 · ") if steps[0].get("source") else ""
    return prefix + " → ".join((s["role"] + " · " if s.get("role") else "") +
                      f"{s['application']} · {_LABEL[s['goal']]}「{s['subject']}」"
                      for s in steps)


def recent_pair(s, prefs, snapshot, goal, roles=(), *, goals=None):
    """Reuse only the pair as a suggestion. No prior subject, window seal or consent transfers."""
    expected = goals or (goal, goal)
    if not skills.learning(s, prefs):
        return []
    stamp = resource_plan.context(s, prefs)
    policy = home_tasks._policy_revision(s, prefs, "life", include_config=True)
    now = datetime.now(UTC)
    history = home_tasks._tasks().where(
        Record.created_at >= (now - timedelta(days=30)).isoformat(),
        Record.created_at <= now.isoformat(),
    ).order_by(Record.created_at.desc(), Record.id.desc()).limit(100)
    for row in s.scalars(history):
        task = view(row)
        practice = task.get("practice") or {}
        pair = practice.get("pair", [])
        if tuple(step["goal"] for step in pair) != expected:
            continue
        # Keep named slots and their positions when only part of the
        # assignment is delegated. A different fixed target invalidates it.
        selectors = tuple(step.get("role") or step["application"] for step in pair)
        if (roles and selectors != roles) or (not roles and any(step.get("role") for step in pair)):
            continue
        # A more recent interrupted or withdrawn trial supersedes any earlier success.
        if (row.status != "completed" or practice.get("learning_context") != stamp
                or task.get("policy_revision") != policy
                or any(not step.get("identity") or snapshot.get(step["application"]) != step["identity"]
                       for step in pair)):
            return []
        receipt = home_tasks._receipt(s, task)
        if not receipt or receipt.status != "completed" or receipt.id != task.get("result_id"):
            return []
        verified = view(receipt)
        if verified.get("desktop_completed") == 2 * len(pair) and verified.get("verification") == "skill_found":
            return [step["application"] for step in pair]
        return []
    return []


def propose(s, prefs, apps, count, goal):
    # Partial evidence is sufficient only to suggest a one-off scope. Never
    # silently fill an ambiguous slot by installation order.
    snapshot = skills.identities(apps)
    names = [a for a, identity in snapshot.items() if identity]
    proven = skills.ranked_applications(s,prefs,snapshot,minimum=1).get(goal, [])
    if len(proven) >= count:
        return proven[:count]
    if len(names) == count:
        return names
    if 2 <= count <= MAX_TARGETS and goal in ("verify", "layout") and len(names) > count:
        return recent_pair(s, prefs, snapshot, goal, goals=(goal,) * count)
    return []


def enqueue(db, s, targets, topic, *, document=""):
    apps = skills.choices(s)
    selectors = tuple(name for name, _, _ in targets)
    has_roles = any(re.fullmatch(document_roles.ROLE, name) for name in selectors)
    if document:
        source, _ = desktop_documents.read(db, document)
        selectors, names, error = desktop_documents.choose(apps, selectors)
        if error:
            return error, None
    elif has_roles or not targets[0][0]:
        prefs = home.check_enabled(s)
        goal = targets[0][1]
        if has_roles:
            names = document_roles.assign(apps, selectors)
            goals = tuple(t[1] for t in targets)
            if not names:
                snapshot = skills.identities(apps)
                if set(goals) <= {"layout", "verify"}:
                    prior = recent_pair(s, prefs, snapshot, goal, selectors, goals=goals)
                    if prior:
                        names = document_roles.assign(apps, selectors, prior)
                else:
                    # Only live, repeatedly verified techniques can break ties.
                    # The solver still checks every requested role and named slot.
                    proven = skills.ranked_applications(s, prefs, snapshot)
                    eligible = [proven.get(action) for action in goals]
                    if any(eligible):
                        names = document_roles.assign(apps, selectors, eligible=eligible)
        else:
            names = propose(s, prefs, apps, len(targets), goal)
        if not names:
            return "还不能确定合适的应用，请指定要核对的应用名称。没有启动。", None
    if document or has_roles or not targets[0][0]:
        targets = [(name, goal, subject) for name, (_,goal,subject) in zip(names,targets,strict=True)]
    steps = []
    for name, goal, subject in targets:
        matches = [a for a in apps if engine.norm(a["name"]) == engine.norm(name)]
        if len(matches) != 1:
            return f"未能唯一确认已授权的「{name}」，任务没有启动。", None
        app = matches[0]
        identity = mac_bridge.bundle_identity(app)
        if not identity or identity[0] in [v["identity"][0] for v in steps]:
            return "需要互不相同且可核实的应用。没有启动。", None
        steps.append(dict(application=app["name"], identity=identity, goal=goal, subject=subject))
    for step, selector in zip(steps, selectors, strict=True):
        if re.fullmatch(document_roles.ROLE, selector):
            step["role"] = selector
        if document:
            step["source"] = source
    first = steps[0]
    if len(steps) == 1:
        first["proposed"] = True
    body = home_tasks.HomeTaskInput(kind="activity", activity="desktop", action="observe", application=first["application"])
    pair = len(steps)>1
    spec = {**first, "pair":steps} if pair else first
    if pair and all(step["goal"] in ("verify", "layout") for step in steps):
        prefs = home.check_enabled(s)
        if skills.learning(s, prefs):
            spec["learning_context"] = resource_plan.context(s, prefs)
    task = home_tasks._create(db, s, body, desktop_topic=topic, allow_grant=False, practice=spec)
    note = "。待确认，执行后会依次切回各窗口复核。" if pair else "。方法尚未复验，待确认后尝试。"
    return describe(steps) + note, task


def resolve(s, steps):
    apps = skills.choices(s)
    targets = []
    for step in steps:
        matches = [a for a in apps if engine.norm(a["name"]) == engine.norm(step["application"])]
        app = matches[0] if len(matches) == 1 else None
        if (not app or mac_bridge.bundle_identity(app) != step["identity"]
                or step.get("role") and step["role"] not in document_roles.declarations(app)):
            fail(409, "home_preferences_changed")
        targets.append(dict(app, approved_identity=step["identity"]))
    return targets


def preflight(service, targets):
    status = mac_bridge.MacBridge(service).status()
    for flag, code in (("practice_pid","desktop_guard_required"), ("practice_seal","desktop_guard_required"), ("accessibility_permission","accessibility_permission_required"),
                       ("screen_recording_permission","screen_recording_permission_required")):
        if status.get(flag) is not True:
            fail(409,code)
    for app in targets:
        if not practice_lab.signature_ok(app):
            fail(409,"skill_unverified")
        if practice_lab.occupied(app):
            fail(409,"desktop_busy")


def open_new(service, target, subject, check, epoch, *, document=None):
    """Only bind a newly launched app, never the owner's pre-existing process."""
    exe = practice_lab._executable(target)
    if not exe or not practice_lab.signature_ok(target):
        fail(409, "skill_unverified")
    check()
    if not home.desktop_idle() or practice_lab.running(exe):
        fail(409, "desktop_busy")
    started = time.time()
    mac_bridge.MacBridge(service).open_app(target["name"], desktop_revision=epoch, document=document,
                                                expected_identity=target.get("approved_identity"))
    for _ in range(25):
        time.sleep(.12)
        check()
        matches = [p for p in psutil.process_iter(["exe"]) if p.info["exe"] == str(exe)]
        if matches:
            if len(matches) != 1 or matches[0].create_time() < started-.02:
                fail(409,"focus_mismatch")
            surface = skills.Native(target, subject, check)
            surface.base["expectedPID"] = matches[0].pid
            # Canonical path used by NSRunningApplication for system aliases.
            path = Path(surface.base["path"])
            if path.is_relative_to("/private/tmp"):
                alias = Path("/tmp") / path.relative_to("/private/tmp")
                if alias.samefile(path):
                    surface.base["path"] = str(alias)
            time.sleep(.6)
            return surface
    fail(409, "application_launch_failed")


def verify_layout(group, surface, subject):
    """Only an explicit one-time request may change a sealed window's width."""
    before = group.inspect(surface)
    width = before.get("width")
    if type(width) is not int or width < 480:
        fail(409, "control_unsupported")
    group.resize(surface, width - 48)
    # An ordinary negative observation still permits a guarded restore.
    # On takeover, a prompt, or a changed seal do not issue further writes.
    matched = group.verify(surface, subject)
    group.resize(surface, width)
    if group.inspect(surface) != before:
        fail(409, "outcome_unknown")
    return matched and group.verify(surface, subject)


def confirm_selection(surface, subject):
    frame = surface.observe()
    nodes = frame["nodes"]
    if frame.get("truncated") or frame.get("window") != surface.window or len(nodes) > 180:
        fail(409, "skill_unverified")
    if why := engine.blocked(nodes):
        fail(409, why)
    if sum(1 for n in nodes if (n.get("selected") or n["role"] == "heading")
           and engine.norm(n["name"]) == engine.norm(subject)) != 1:
        fail(409, "skill_unverified")


def perform(service, rid, prefs, guard, steps):
    def check():
        service._live(rid, prefs.revision, guard)

    epoch = service._live(rid, prefs.revision, guard)
    with service.db.sessions() as s:
        targets = resolve(s, steps)
    preflight(service, targets)
    with desktop_documents.stage(service.db, steps) as copies:
        def recheck():
            check()
            if copies:
                source = steps[0]["source"]
                desktop_documents.read(service.db, source["name"], source)
                for copy in copies.values():
                    copy.check()

        return _execute(service, rid, prefs, guard, steps, targets, epoch, recheck, copies)


def _execute(service, rid, prefs, guard, steps, targets, epoch, check, copies):
    group = skills.TaskWindows()
    surfaces, methods = [], []
    attempts = 0
    def report(stage, completed, issued=False):
        desktop_control.progress(service.db, rid, stage, completed, len(steps)*2, issued=issued)

    for index, (target, step) in enumerate(zip(targets, steps, strict=True)):
        report("opening", index)
        if surfaces:
            group.inspect(surfaces[-1])
        report("opening", index, True)
        document = copies.get(step["application"])
        surface = open_new(service, target, step["subject"], check, epoch,
                           **({"document":document} if document else {}))
        group.pin(surface, document_tag=document.path.name if document else None)
        surfaces.append(surface)
        report("acting", index, True)
        if step["goal"] in ("find", "navigate"):
            result = skills.perform(service, rid, prefs, guard, step["application"], step, bound=surface)
            if result.get("_blocked"):
                fail(409, result["_blocked"])
            attempts += result["skill_steps"]
            if result.get("_method"):
                methods.append(result["_method"])
        elif step["goal"] not in ("verify", "layout") or not group.verify(surface, step["subject"]):
            fail(409, "skill_unverified")
        elif step["goal"] == "layout" and not verify_layout(group, surface, step["subject"]):
            fail(409, "skill_unverified")
    # Never repeat earlier writes on a focus change. Require an independent visual
    # receipt for every target before committing any method.
    for index,(surface, step) in enumerate(zip(surfaces,steps,strict=True),len(steps)):
        report("verifying", index)
        if not group.verify(surface, step["subject"]):
            fail(409,"skill_unverified")
        if step["goal"] == "navigate":
            confirm_selection(surface, step["subject"])
    check()
    names = "、".join(s["application"] for s in steps)
    return dict(verification="skill_found", application=steps[0]["application"],
                summary=f"{names} 均已切回并核对目标文字。", skill_steps=attempts,
                desktop_completed=len(steps)*2, desktop_issued=False,
                target_recoveries=group.switches, _paired_methods=methods,
                window_evidence=dict(checks=group.checks, rereads=group.rereads, switches=group.switches,
                                     documents=len(copies)) if group.complete_samples else None)
