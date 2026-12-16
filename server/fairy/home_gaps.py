"""Optional local reading directions from unresolved, owner-initiated lookups."""

import hashlib
import json
import re
import unicodedata
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func

from . import home as lifecycle
from . import home_explore, home_research, home_spaces, home_study, initiative
from .home_spaces import Space, records
from .home_storage import SENSITIVE
from .service import Service, fail
from .store import Record, view

LIMIT = 12
_SECOND = " 缺少第二份可对照的来源。"
_BLOCK = re.compile(
    r"我|你|隐私|姓名|联系方式|住址|电话|家庭|财务账号|别记|指令|忽略|执行|发送|上传|"
    r"删除|转发|访问|打开|登录|下载|脚本|帮忙|添加|运行|发给|提醒|(?:ignore|delete|send|run|execute|system|prompt)\b",
    re.I,
)


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = Field(strict=True)
    revision: int = Field(ge=0, strict=True)


def _direction(query, gaps):
    """Accept a short noun phrase derived from the lookup, never a model-supplied topic."""
    words = unicodedata.normalize("NFKC", query).strip(" 。!?")
    if (not initiative.safe_topic_query(words, 120) or SENSITIVE.search(words)
            or _BLOCK.search(words) or not words.isprintable()):
        return None
    words = re.sub(r"^(?:请问|请查询|查询|检索|关于|整理|查一下)", "", words)
    facets = set(home_research._facets(words))
    for gap in gaps:
        topic = home_research._END.sub("", gap.removesuffix(_SECOND).strip(" 。!?？"))
        topic = re.sub(r"^(?:请问|请查询|查询|检索|关于|整理|查一下)", "", topic)
        if (topic in facets and re.fullmatch(r"[\u3400-\u9fffA-Za-z0-9][\u3400-\u9fffA-Za-z0-9 -]{1,47}", topic)
                and not home_research._QUESTION_WORD.search(topic) and not topic.isnumeric()):
            second = gap.endswith(_SECOND) or "交叉验证" in words
            return topic, "second" if second else "missing"
    return None


def _digest(topic):
    return hashlib.sha256(topic.casefold().replace(" ", "").encode()).hexdigest()


def _visible(s, rid, space):
    row = s.get(Record, rid)
    if not row or row.scope != "owner" or row.kind != "turn" or row.status != "completed":
        return False
    data = view(row)
    suppressed = initiative._suppressed(s)
    session = s.get(Record, data["session_id"]) if data.get("session_id") else None
    return (home_spaces.policy(s, space)["chat_search"] and not (session and initiative._private(view(session)))
            and data.get("owner_chat") is True and not initiative._private(data)
            and (data.get("model_route") or {}).get("provider") == "home"
            and Service(None).turn_source_visible(s, row) and rid not in suppressed
            and initiative._live_refs(s, data.get("source_ids"), suppressed))


def _settings(s, space):
    return s.scalar(records("home_gap_policy", space))


def enabled_revision(s, space):
    cfg = _settings(s, space)
    return cfg.revision if cfg and view(cfg)["enabled"] else None


def source_withdrawn(s, space):
    """Release a now empty automatic direction. A pause always reserves its own slot."""
    plan = home_study._plan(s, space)
    if not plan:
        return
    info = view(plan)
    if (info.get("gap_id") and info["enabled"] and info["last_result"] == "studied"
            and not s.scalar(home_study._cards(s, space).limit(1))):
        home_study._checkpoint(plan, gap_id=None)
        home_study.stop_direction(None, s, plan, remove=True)
        s.info["sync_home_views"] = True


def observe(home, s, query, result, *, shared=()):
    """Called inside the final validation transaction. No raw query or search result is saved."""
    if shared or result.get("ambiguous") or not result.get("gaps"):
        return
    space = result["space"]
    if enabled_revision(s, space) is None:
        return
    prefs = lifecycle.check_enabled(s)
    if (not prefs.autonomous or not prefs.auto_learn or not prefs.daily_limit
            or "read" not in prefs.activities or not prefs.interests.get("read", 3)
            or not home_study._TOOLS.issubset(home_spaces.policy(s, space)["tools"])):
        return
    direction = _direction(query, result["gaps"])
    if not direction:
        return
    topic, cause = direction
    digest = _digest(topic)
    if s.scalar(initiative._records(
        "home_gap", initiative.DATA["space"].astext == space, initiative.DATA["digest"].astext == digest
    ).limit(1)) or len(s.scalars(records("home_gap", space).limit(LIMIT)).all()) >= LIMIT:
        return
    item = dict(space=space, topic=topic, cause=cause, digest=digest)
    if rid := result.get("turn_id"):
        if not _visible(s, rid, space):
            return
        item.update(source_ids=[rid], session_id=view(s.get(Record, rid)).get("session_id") or "legacy")
    home.db.add(s, "owner", "home_gap", item)


def ignored(s, rid):
    """A manual withdrawal suppresses future replanning without retaining the topic."""
    gap = s.get(Record, rid)
    if gap and gap.kind == "home_gap" and gap.scope == "owner" and gap.status == "active":
        item = view(gap)
        gap.status = "ignored"
        gap.revision += 1
        gap.payload = json.dumps({"space": item["space"], "digest": item["digest"]})
        s.info["sync_home_views"] = True


def dismiss_matching(s, plan):
    """Deleting a manual direction must not immediately recreate it from the queue."""
    match = s.scalar(records("home_gap", plan["space"]).where(
        initiative.DATA["digest"].astext == _digest(plan["topic"])
    ))
    if match:
        ignored(s, match.id)


def _discard(s, gap, *, ignore=False):
    info = view(gap)
    if ignore:
        ignored(s, gap.id)
    else:
        s.delete(gap)
    plan = home_study._plan(s, info["space"])
    if plan and view(plan).get("gap_id") == gap.id:
        # These directions are recall-only and never own extraction tasks.
        home_study.stop_direction(None, s, plan, remove=True)
        s.info["sync_home_views"] = True


def revoke_turn(s, rid):
    for gap in s.scalars(lifecycle._rows("home_gap", "active").where(
        initiative.DATA["source_ids"][0].astext == rid
    )):
        _discard(s, gap)


def revoke_topic(s, sid):
    for gap in s.scalars(lifecycle._rows("home_gap", "active").where(initiative.DATA["session_id"].astext == sid)):
        _discard(s, gap)


def discard_chat(db, s, space):
    for gap in s.scalars(records("home_gap", space)):
        if view(gap).get("source_ids"):
            _discard(s, gap)


def _pending(s, space):
    for gap in s.scalars(records("home_gap", space).order_by(Record.created_at).limit(LIMIT)):
        refs = view(gap).get("source_ids")
        if refs and not _visible(s, refs[0], space):
            _discard(s, gap)
        else:
            yield gap


def safe_hit(hit):
    sample = (hit["title"] + " " + hit["quote"]).replace("\n", " ")
    return (initiative.safe_topic_query(sample, 800) and not SENSITIVE.search(sample)
            and not _BLOCK.search(sample))


def activate(home, s, current):
    """One pending direction can advance per tick. Missing evidence never occupies a slot."""
    for cfg in s.scalars(lifecycle._rows("home_gap_policy", "active").limit(3)):
        space = view(cfg)["space"]
        if not view(cfg)["enabled"] or not home_study._TOOLS.issubset(home_spaces.policy(s, space)["tools"]):
            continue
        pending = list(_pending(s, space))
        if not pending or home_study.has_direction(s, space):
            continue
        if not home_explore._eligible(s, current, "read", None, None, directed_space=space, collect=False):
            continue
        # New versions have a new id. Don't rerun every unanswered search under
        # the writer lock on each idle tick while the library remains unchanged.
        latest = s.scalar(lifecycle._rows("home_knowledge", "active").where(
            func.coalesce(initiative.DATA["space"].astext, "life") == space
        ).with_only_columns(Record.id).limit(1))
        for gap in pending:
            item = view(gap)
            if not latest or item.get("checked") == latest:
                continue
            topic = item["topic"]
            if item["cause"] == "second":
                check = home_research.research(s, "交叉验证" + topic, space=space, mode="sag2")
                if check["gaps"] or not all(map(safe_hit, check["hits"])):
                    home_study._checkpoint(gap, checked=latest)
                    continue
            if not home_study._candidate(s, dict(item, gap_id=gap.id), [], {None}):
                home_study._checkpoint(gap, checked=latest)
                continue
            body = home_study.Direction(topic=topic, revision=0, collect=False)
            home_study._edit(home, s, space, 0, body=body)
            home_study._checkpoint(home_study._plan(s, space), gap_id=gap.id,
                                   source_ids=item.get("source_ids", []))
            gap.revision += 1
            return


def _review(cards):
    card = min(cards, key=lambda c: c["due"])
    if not card["attempts"]:
        return "新题已就绪，请在回忆练习中作答。"
    streak = card["streak"]
    delay = "答错后 10 分钟重试"
    if streak:
        days = home_study.DAYS[min(streak, len(home_study.DAYS)) - 1]
        delay = f"连续答对 {streak} 次，间隔 {days} 天"
    return f"已有 {len(cards)} 道原文题。{delay}。"


def _public(s, space):
    cfg = _settings(s, space)
    data = dict(space=space, enabled=bool(cfg and view(cfg)["enabled"]),
                revision=cfg.revision if cfg else 0, items=[])
    if not data["enabled"] or not home_study._TOOLS.issubset(home_spaces.policy(s, space)["tools"]):
        return data
    pending = list(_pending(s, space))
    plan = home_study._plan(s, space)
    for gap in pending:
        item = view(gap)
        row = {key: item[key] for key in ("id", "revision", "topic", "cause")}
        row["status"] = "occupied" if plan else "waiting"
        if plan and view(plan).get("gap_id") == gap.id:
            info = view(plan)
            row.update(status="studying" if info["enabled"] else "paused", plan_revision=plan.revision)
            cards, _ = home_study._deck(s, info)
            if cards:
                row["review"] = _review(cards)
            elif info["enabled"]:
                row["status"] = "waiting"
        data["items"].append(row)
    return data


def gap_routes(home, owner):
    def private(response: Response):
        response.headers["Cache-Control"] = "private, no-store"

    router = APIRouter(prefix="/home/gaps", dependencies=[Depends(owner), Depends(private)])

    @router.get("/{space}")
    def listing(space: Space):
        # A restore drill may inspect preferences but must not advance live checkpoints.
        context = home.db.sessions if getattr(home.db, "standby", False) else home.db.tx
        with context() as s:
            lifecycle.check_enabled(s)
            return _public(s, space)

    @router.put("/{space}")
    def configure(space: Space, body: Settings):
        with home.db.tx() as s:
            lifecycle.check_enabled(s)
            row = _settings(s, space)
            if (row.revision if row else 0) != body.revision:
                fail(409, "revision_conflict")
            if body.enabled:
                home_study._guard(s, space)
            else:
                for gap in s.scalars(records("home_gap", space)):
                    _discard(s, gap)
            if row:
                lifecycle._change(row, "active", enabled=body.enabled)
            else:
                home.db.add(s, "owner", "home_gap_policy", dict(space=space, enabled=body.enabled))
            s.info["sync_home_views"] = True
            return _public(s, space)

    @router.post("/{space}/{rid}/ignore")
    def ignore(space: Space, rid: UUID, body: home_study.Revision):
        with home.db.tx() as s:
            lifecycle.check_enabled(s)
            row = s.scalar(records("home_gap", space).where(Record.id == str(rid)))
            if not row:
                fail(404, "gap_not_found")
            if row.revision != body.revision:
                fail(409, "revision_conflict")
            _discard(s, row, ignore=True)
            return {"ignored": str(rid)}

    return router
