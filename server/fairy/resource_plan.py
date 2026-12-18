"""V26. Plans contain only bounded evidence, never dispatchable instructions."""
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import select

from . import embodiment, growth, home_spaces, world
from .home_policy import LABELS
from .store import Record, view

LIMIT = 3
RETRY = {"reader_only_format", "book_extract_failed", "no_media_evidence",
         "media_extract_failed", "home_source_too_large"}
SHELF = {"read", "music", "video"}
VERIFIED = {"source_indexed", "text_extracted", "playback_progress_verified", "game_finished", "feed_verified"}


def context(s, prefs):
    return [embodiment.require_active(s), prefs.revision, home_spaces.policy(s, "life")["revision"],
            growth.settings(s)[1]]


def observation(s, prefs, goal, selected, missing, learned=False):
    now = world.clock()
    window = world.qualifiers(None, now.isoformat(), (now + timedelta(minutes=10)).isoformat(), "observation")
    return dict(window=window, goal=goal, selected=selected, missing=sorted(missing), learned=learned,
                context=context(s, prefs), observed_at=window["valid_from"], attempts=[])


def current(s, prefs, plan):
    window = plan["window"]
    return (datetime.fromisoformat(window["valid_from"]) <= world.clock() < datetime.fromisoformat(window["valid_to"])
            and context(s, prefs) == plan["context"])


def method(item):
    return item["kind"] + Path(item["path"]).suffix.lower()


def experience(s, stamp, current):
    """Rebuild from still-live receipts. Losing evidence immediately loses its influence."""
    from .home import _rows
    if growth.settings(s)[0] == "off":
        return {}
    rows = []
    for row in s.scalars(_rows("home_activity", "completed").limit(64)):
        item = view(row)
        plan = item.get("resource_plan", {})
        if (plan.get("context") == stamp and item.get("verification") in ("source_indexed", "text_extracted")
                and item.get("source_ids") and plan.get("attempts")
                and timedelta() <= current - datetime.fromisoformat(row.created_at) < timedelta(days=30)):
            rows.append((item["source_ids"][0], plan))
    if not rows:
        return {}
    live = set(s.scalars(select(Record.id).where(Record.scope == "owner", Record.kind == "home_knowledge",
        Record.status == "active", Record.id.in_([key for key, _ in rows]))))
    scores = Counter()
    for key, plan in [(k, p) for k, p in rows if k in live][:12]:
        for event in plan["attempts"]:
            scores[event["method"]] += 1 if event["result"] in VERIFIED else -1
    return dict(scores)


def readable(item):
    return (Path(item["path"]).suffix.lower() in (".txt", ".md", ".pdf", ".docx")
            and item["size"] <= 8 * 1024 * 1024)


def available(s, sources):
    from .home_media import _library_state
    revoked, ratings = _library_state(s, sources)
    return Counter(v["kind"] for k, v in sources.items()
                   if k not in revoked and ratings.get(k) != -1 and (v["kind"] != "read" or readable(v)))


def select_idle(s, prefs, request, sources, alternatives):
    """Only autonomous leisure can change activity. Never promote a local read into desktop input."""
    if request.activity not in SHELF:
        return
    missing = SHELF.intersection(prefs.activities) - available(s, sources).keys()
    if request.activity not in missing:
        return
    for _, candidate, reason in alternatives(missing):
        if candidate.requires_desktop() and not request.requires_desktop():
            continue
        if candidate.activity == "douyin" and request.activity != "video":
            continue
        return candidate, reason, observation(s, prefs, request.activity, candidate.activity, missing)


def counts(s):
    from . import home_requests, home_tasks
    tasks = Counter(s.scalars(home_tasks._tasks().with_only_columns(Record.status).where(
        Record.status.in_(("running", "queued")))))
    pending = sum(home_requests.pending(s, q) for q in s.scalars(
        home_requests._requests().where(Record.status == "active")))
    return dict(active=True, pending=pending, running=tasks["running"], waiting=tasks["queued"])


def report(home, counts_only=False):
    from . import home_requests
    from .home import _history, host_active, check_enabled
    empty = dict(active=False, pending=0, running=0, waiting=0)
    if not counts_only:
        empty.update(tools=[], skills=[], peers=0, recent=[], resources=[], experience=[])
    with home.db.sessions() as s:
        if not host_active(s) or home.db.standby:
            return empty
        prefs = check_enabled(s)
        if counts_only:
            embodiment.require_active(s)
            return counts(s)
        stamp = context(s, prefs)
    sources = home._sources() if SHELF.intersection(prefs.activities) else {}
    with home.db.sessions() as s:
        if not host_active(s) or context(s, check_enabled(s)) != stamp:
            return empty
        blocked = home_requests.blockers(s)
        inventory = available(s, sources)
        resources = []
        for kind in prefs.activities:
            if kind not in SHELF:
                continue
            state = ("等待处理" if kind in blocked else "兴趣已停用" if not prefs.interests.get(kind, 3)
                     else "待核实" if inventory[kind] else "暂无可用素材")
            resources.append(dict(kind=kind, label=LABELS[kind], count=inventory[kind], state=state))
        recent = []
        for row in _history(s, 40):
            plan = row.get("resource_plan")
            if not plan or plan["context"][:3] != stamp[:3]:
                continue
            verified = row["status"] == "completed" and row.get("verification") in VERIFIED
            recent.append(dict(id=row["id"], goal=LABELS[plan["goal"]], selected=LABELS[plan["selected"]],
                missing=[LABELS[k] for k in plan["missing"]], status=row["status"], verified=verified,
                learned=plan["learned"], attempts=plan["attempts"], at=plan["observed_at"]))
        scores = experience(s, stamp, world.clock())
        from . import resource_tools
        snapshot = resource_tools.snapshot(s)
        return dict(**counts(s), tools=snapshot["tools"], skills=snapshot["skills"], peers=snapshot["peers"],
                    resources=resources, recent=recent[:8],
                    experience=[dict(method=k, score=v) for k,v in sorted(scores.items())])



def volume_free(root):
    import shutil

    return shutil.disk_usage(root).free


def register(registry, home):
    """Host-provided readers use the same permission and prediction loop as other instruments."""
    import asyncio
    import os
    from .read_tools import Tool, Method, Observation

    async def measure(read, metric):
        root = next((p for p in (home.storage.root, *home.storage.root.parents) if p.exists()), None)
        if root is None:
            return None
        available = await asyncio.to_thread(read, root)
        return Observation(available // (1024 * 1024), metric, "MiB", world.clock())

    def blocks(root):
        state = os.statvfs(root)
        return state.f_bavail * state.f_frsize

    def enabled():
        return not home.db.standby

    registry.add(Tool("volume_space", "本机可用磁盘空间", "volume_space", "核实当前资料盘可用空间", (
        Method("usage", "卷容量统计", lambda metric: measure(volume_free, metric), enabled),
        Method("blocks", "可用块复核", lambda metric: measure(blocks, metric), enabled),
    ), metric="free_space", unit="MiB", bounds=(0, 2**50), max_age=5))
