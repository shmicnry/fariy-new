"""Restartable reading, practice and review. No material can grant a permission."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import cast, func, select, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import aliased

from . import home_library, home_methods, home_patterns, home_spaces, home_tasks, initiative
from .home import _change, check_enabled
from .home_spaces import Space, records, require_tool
from .service import fail
from .store import Record, view

MAX_SAMPLE = 32_000
LESSON = (
    "id",
    "title",
    "summary",
    "verified",
    "checks",
    "source_ids",
    "reviews",
    "created_at",
    "version",
    "location",
    "partial",
    "next_review",
)
SKILL = ("id", "title", "method", "checks", "uses", "source_ids", "created_at", "example")


@dataclass(frozen=True)
class _Coverage:
    kind: str | None
    partial: bool | None
    truncated: bool

    @classmethod
    def read(cls, source):
        return cls(source.get("source_type"), source.get("partial"), len(source["text"]) > MAX_SAMPLE)

    @property
    def limited(self):
        return self.truncated or home_library.limited_media(self.kind, self.partial)

    def lesson(self, location):
        return {
            "partial": self.limited,
            "sample_truncated": self.truncated,
            "location": home_library.coverage_location(location, self.kind, self.partial),
        }


def _linked(kind, space):
    """Check pre-upgrade rows against current evidence without loading entire books."""
    source = aliased(Record)
    data = cast(source.payload, JSONB)
    return (
        select(
            Record,
            data["source_type"].astext,
            data["partial"],
            func.length(data["text"].astext) > MAX_SAMPLE,
        )
        .join(source, source.id == initiative.DATA["source_ids"][0].astext)
        .where(
            Record.scope == "owner",
            Record.status == "active",
            Record.kind == kind,
            initiative.DATA["space"].astext == space,
            source.scope == "owner",
            source.kind == "home_knowledge",
            source.status == "active",
            func.coalesce(data["space"].astext, "life") == space,
        )
    )


def _derived(s, kind, rid):
    return s.scalar(
        select(Record)
        .where(
            Record.scope == "owner",
            Record.kind == kind,
            text("payload::jsonb->'source_ids'->>0 = :rid").bindparams(rid=rid),
        )
        .order_by(Record.created_at.desc())
        .limit(1)
    )


def _material(s, task):
    home_tasks.ensure_running(s, task)
    return view(home_library.require_source(s, task["knowledge_id"], task["space"]))


def _evidence(source, quote):
    if not quote:
        return None
    # Find the actual indexed passage. Avoid inventing page numbers or timestamps.
    for location, part in home_library.passages(source["text"], source["locations"]):
        if quote[:32] in part:
            return location, quote if quote in part else part[:240]
    return None


def _draft(home, task):
    with home.db.sessions() as s:
        source = _material(s, task)
        goal = home_spaces.policy(s, task["space"])["goal"]
        sample = source["text"][:MAX_SAMPLE]
        coverage = _Coverage.read(source)
        proposal = None if coverage.limited else home_methods.propose(sample, goal)
        excerpt = _evidence(source, home_methods.digest(sample, goal))
    if not excerpt:
        fail(422, "no_verifiable_passage")
    with home.db.tx() as s:
        _material(s, task)
        lesson = _derived(s, "home_learning", source["id"])
        if not lesson:
            lesson = home.db.add(
                s,
                "owner",
                "home_learning",
                {
                    "space": task["space"],
                    "source_ids": [source["id"]],
                    "title": source["title"],
                    "version": source["version"],
                    "proposal": proposal,
                    "summary": excerpt[1],
                    "excerpt": excerpt[1],
                    **coverage.lesson(excerpt[0]),
                    "reviews": 0,
                },
                "draft",
            )
        return {"status": "queued", "checkpoint": 1}


def _example(rule):
    if rule["method"] in home_patterns.METHODS:
        return home_patterns.example(rule)
    if rule["method"] == "按样例换算":
        return "示例输入 · 7 " + rule["unit"]
    if rule["method"] == "按字段提取":
        return "识别字段 · " + "、".join(rule["labels"])
    return "匹配关键词 · " + "、".join(rule["anchors"])


def _verify(home, task):
    with home.db.sessions() as s:
        source = _material(s, task)
        draft = _derived(s, "home_learning", source["id"])
        if not draft:
            fail(409, "draft_missing")
        info = view(draft)
        if draft.status == "active":
            return {"status": "completed", "checkpoint": 2, "result_id": draft.id}
        sample = source["text"][:MAX_SAMPLE]
        coverage = _Coverage.read(source)
        # A saved draft can predate the extraction coverage checks.
        if coverage.limited or info["partial"]:
            rule, checks = None, 0
        else:
            rule, checks = home_methods.practice(info["proposal"], sample)
        grounded = info["summary"] in source["text"]
        if not grounded:
            fail(409, "passage_changed")
    with home.db.tx() as s:
        current = _Coverage.read(_material(s, task))
        if current != coverage:
            fail(409, "passage_changed")
        row = s.get(Record, draft.id)
        if not row or row.status not in ("draft", "active"):
            fail(409, "draft_missing")
        if row.status == "draft":
            space = task["space"]
            tools = home_spaces.policy(s, space)["tools"]
            summary = info["summary"]
            if info["proposal"] and not rule and not coverage.limited:
                method = info["proposal"]["method"]
                if method in ("按样例换算", home_patterns.AFFINE):
                    summary += "（样例不足或结果不一致，未采用换算规则。）"
                elif method == home_patterns.TEMPLATE:
                    summary += "（样例不足或格式不一致，未采用文本模板。）"
            if rule and "skills" in tools and not _derived(s, "home_recipe", source["id"]):
                home.db.add(
                    s,
                    "owner",
                    "home_recipe",
                    {
                        "space": space,
                        "source_ids": [source["id"]],
                        "title": info["title"],
                        "method": rule["method"],
                        "rule": rule,
                        "checks": checks,
                        "uses": 0,
                        "example": _example(rule),
                    },
                )
            _change(
                row,
                "active",
                verified=bool(rule),
                checks=1 + checks,
                summary=summary,
                **coverage.lesson(info["location"]),
                next_review=(datetime.now(UTC) + timedelta(days=1)).isoformat(),
            )
            home.db.emit(s, "owner", "home.learned", {"id": row.id, "space": space})
        home_tasks.complete_step(home.db, s, task, result_id=row.id, checkpoint=2)
    try:
        home.storage.sync(home.db)
    except OSError:
        pass  # The lesson is durable. A later sync can refresh the mirror.
    return {"status": "completed", "checkpoint": 2, "result_id": draft.id}


def step(home, task):
    if task["kind"] == "explore":
        from .home_explore import explore_next

        receipt = explore_next(home, task=task)
        if not receipt or receipt["status"] != "completed":
            return {"status": "blocked", "code": (receipt or {}).get("verification", "no_new_source")}
        return {"status": "completed", "checkpoint": 1, "result_id": receipt["id"]}
    if task["kind"] != "learn" or task["checkpoint"] not in (0, 1):
        fail(409, "invalid_learning_checkpoint")
    return _draft(home, task) if task["checkpoint"] == 0 else _verify(home, task)


def review_due(home, current=None):
    """Recheck one life-space lesson after 1, 3 and 7 days. Stop after a failed check."""
    current = current or datetime.now(UTC)
    with home.db.tx() as s:
        prefs = check_enabled(s)
        if (
            home_tasks.busy(s, current)
            or not prefs.auto_learn
            or not prefs.autonomous
            or not prefs.daily_limit
            or "learn" not in home_spaces.policy(s, "life")["tools"]
            or not initiative._locale_allowed({**initiative._prefs(s), "enabled": True}, current)
            or initiative._occupied(s, current)
        ):
            return None
        row = s.scalar(
            records("home_learning", "life")
            .where(
                text("payload::jsonb->>'next_review' <= :clock").bindparams(clock=current.isoformat()),
            )
            .order_by(text("payload::jsonb->>'next_review'"))
            .limit(1)
        )
        if not row:
            return None
        item = view(row)
        rid = item["source_ids"][0]
        data = view(home_library.require_source(s, rid, "life"))
        coverage = _Coverage.read(data)
        recipe = _derived(s, "home_recipe", rid)
        valid = item["excerpt"] in data["text"]
        if recipe and recipe.status == "active":
            if coverage.limited:
                # The excerpt can remain valid even when the old skill cannot.
                _change(recipe, "rejected")
            elif "skills" in home_spaces.policy(s, "life")["tools"]:
                tested, _ = home_methods.practice(item["proposal"], data["text"][:MAX_SAMPLE])
                valid = valid and tested == view(recipe)["rule"]
                if not valid:
                    _change(recipe, "rejected")
        count = item["reviews"] + 1
        due = current + timedelta(days=3 if count == 1 else 7) if valid and count < 3 else None
        _change(
            row,
            "active" if valid else "invalid",
            verified=item["verified"] and valid and not coverage.limited,
            **coverage.lesson(item["location"]),
            reviews=count,
            next_review=due.isoformat() if due else None,
        )
        home.db.emit(s, "owner", "home.reviewed", {"id": row.id, "passed": valid})
        return {"id": row.id, "reviewed": valid}


def _public(row, fields):
    data = view(row)
    return {key: data[key] for key in fields}


def _skill(s, space, rid):
    row = s.scalar(records("home_recipe", space).where(Record.id == rid))
    if not row:
        fail(404, "skill_not_found")
    source = home_library.require_source(s, view(row)["source_ids"][0], space)
    return row, _Coverage.read(view(source))


def _use(s, space, rid, value):
    require_tool(s, space, "skills")
    row, coverage = _skill(s, space, rid)
    if coverage.limited:
        fail(404, "skill_not_found")
    info = view(row)
    output = home_methods.apply(info["rule"], value)
    if not output:
        fail(422, "skill_input_mismatch")
    _change(row, "active", uses=info["uses"] + 1)
    result = {"output": output, "method": info["method"], "source_id": info["source_ids"][0]}
    if hint := home_library.coverage_hint(coverage.kind, coverage.partial):
        result["coverage"] = hint
    return result


def apply_in_chat(home, title, value):
    """Chat has access only to the life space. No fuzzy selection between namesakes."""
    with home.db.tx() as s:
        check_enabled(s)
        require_tool(s, "life", "skills")
        query = _linked("home_recipe", "life")
        if title:
            query = query.where(initiative.DATA["title"].astext == title)
        candidates = s.execute(query.limit(101)).all()
        if len(candidates) > 100:
            return "可选方法太多，请指定资料名。", {}
        matches = [
            row for row, *meta in candidates
            if not _Coverage(*meta).limited and (title or home_methods.apply(view(row)["rule"], value))
        ]
        if not matches:
            return "没有找到适用的已验证技能，请先提供样例或核对资料名。", {}
        if len(matches) > 1:
            return "有多个可能适用的方法，请用“使用学到的技能 资料名 输入”指定一个。", {}
        title = view(matches[0])["title"]
        result = _use(s, "life", matches[0].id, value)
        source = home_library.require_source(s, result["source_id"], "life")
        hint = result.get("coverage", "")
        return f"按《{title}》{hint}的「{result['method']}」处理，结果为 {result['output']}", {
            source.id: source.revision
        }


class Trial(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=8000)


def growth_routes(home, owner):
    def private(response: Response):
        response.headers["Cache-Control"] = "private, no-store"

    router = APIRouter(prefix="/home/growth/{space}", dependencies=[Depends(owner), Depends(private)])

    @router.get("")
    def growth(space: Space):
        with home.db.sessions() as s:
            check_enabled(s)

            def page(kind, fields):
                query = _linked(kind, space).order_by(Record.created_at.desc()).limit(100)
                results = []
                for row, *meta in s.execute(query):
                    coverage = _Coverage(*meta)
                    if kind == "home_recipe" and coverage.limited:
                        continue
                    item = _public(row, fields)
                    if kind == "home_learning":
                        item.update(coverage.lesson(item["location"]))
                        if coverage.limited:
                            item["verified"] = False
                    elif hint := home_library.coverage_hint(coverage.kind, coverage.partial):
                        item["coverage"] = hint
                    results.append(item)
                return results

            return {"lessons": page("home_learning", LESSON), "skills": page("home_recipe", SKILL)}

    @router.post("/skills/{rid}/run")
    def run(space: Space, rid: str, body: Trial):
        with home.db.tx() as s:
            check_enabled(s)
            return _use(s, space, rid, body.text)

    @router.post("/skills/{rid}/reject")
    def reject(space: Space, rid: str):
        with home.db.tx() as s:
            check_enabled(s)
            row, _ = _skill(s, space, rid)
            _change(row, "rejected")
            lesson = _derived(s, "home_learning", view(row)["source_ids"][0])
            if lesson and lesson.status == "active":
                _change(lesson, "active", verified=False)
            home.db.emit(s, "owner", "home.skill_rejected", {"id": rid})
        home.storage.sync(home.db)
        return {"rejected": rid}

    return router
