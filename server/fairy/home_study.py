"""Opt-in local reading directions and source-bound, spaced retrieval practice."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from datetime import UTC, datetime, timedelta
from itertools import islice
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text

from . import home as lifecycle
from . import home_explore, home_library, home_tasks
from .home_compare import (
    answer_key, bounded_excerpt, clauses, copy_key, sentence_bounds, unconfirmed,
)
from .home_spaces import Space, policy, records, require_tool
from .home_wiki import Follow
from .service import fail
from .store import Record, view

LIMIT = 24
DAYS = (1, 3, 7, 14, 30)
_TOOLS = {"learn", "search"}


def _now():
    return datetime.now(UTC)


class Direction(Follow):
    revision: int = Field(ge=0)
    collect: bool = Field(strict=True)


class Revision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)


class Reference(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID


class Answer(Reference, Revision):
    answer: str = Field(max_length=120, pattern=r"^[^\x00]*$")


def _plan(s, space):
    return s.scalar(records("home_study", space))


def has_direction(s, space="life"):
    """A pause must not switch the shelf back to untargeted collection."""
    return _plan(s, space) is not None


def _guard(s, space, collect=False):
    lifecycle.check_enabled(s)
    for tool in _TOOLS:
        require_tool(s, space, tool)
    if collect:
        require_tool(s, space, "import")


def _cards(s, space):
    # Only references live here. A withdrawal or replacement also invalidates old
    # records from a backup even if it predates cascading recall revocation.
    return records("home_recall", space).where(
        text("""EXISTS (
            SELECT 1 FROM records k WHERE k.id = records.payload::jsonb->'source_ids'->>0
              AND k.kind='home_knowledge' AND k.scope='owner' AND k.status='active'
              AND COALESCE(k.payload::jsonb->>'space','life') = :space)
            AND records.payload::jsonb->>'plan_id' IN (
              SELECT d.id FROM records d WHERE d.kind='home_study'
              AND d.scope='owner' AND d.status='active' AND d.payload::jsonb->>'space'=:space)
        """).bindparams(space=space)
    )


def _key(value):
    return unicodedata.normalize("NFKC", value).casefold().strip(" \t\r\n。！？")


# Only an affirmative clause about the direction may supply a missing word.
_RELATION = re.compile(
    r"分别为|负责人为|位于|采用|包括|需要|必须|使用|负责(?!人)|等于|是|为|：|:|=>|→|\bis\b",
    re.I,
)
_UNRESOLVED = re.compile(r"取消|尚未|预计|多少|什么|谁|何时|不再|并未|未曾")


def _cloze(topic, quote):
    wanted = set(home_library.terms(topic))
    # Untargeted self-review passes an empty topic after checking the source.
    if topic and not wanted:
        return None
    fallback = None
    for part in re.split(r"[。！!；;\r\n]|(?<=[?？])", quote):
        line = part.strip()
        if not 4 <= len(line) <= 180 or unconfirmed(line) or _UNRESOLVED.search(line):
            continue
        for clause in clauses(line):
            clause = clause.strip()
            if not wanted.issubset(home_library.terms(clause)):
                continue
            match = _RELATION.search(clause)
            if match:
                lead, answer = clause[:match.end()].strip(), clause[match.end():].strip()
                if (len(lead) >= 3 and wanted.issubset(home_library.terms(lead))
                        and 1 <= len(answer) <= 48 and any(c.isalnum() for c in answer)):
                    return lead, answer
            elif not fallback and 12 <= len(clause) <= 120:
                words = clause.split()
                tail = " ".join(words[-2:]) if len(words) >= 5 else clause[-min(8, len(clause) // 2):]
                lead = clause[:-len(tail)].strip()
                if (2 <= len(tail) <= 48 and any(c.isalnum() for c in tail)
                        and wanted.issubset(home_library.terms(lead))):
                    fallback = lead, tail
    return fallback


def _hits(s, info, *, include_passage_id=False):
    hits = home_library.search(
        s, info["topic"], 60, space=info["space"], whole_sentences=True,
        include_passage_id=include_passage_id,
    )
    if info.get("gap_id"):
        from .home_gaps import safe_hit

        return [hit for hit in hits if safe_hit(hit)]
    return hits


def _live_question(s, item):
    space = item["space"]
    plan = view(_plan(s, space))
    source = view(home_library.require_source(s, item["source_ids"][0], space))
    row = s.get(Record, item["passage_id"])
    if (
        not row
        or row.kind != "home_passage"
        or row.scope != "owner"
        or row.status != "active"
    ):
        fail(404, "knowledge_not_found")
    part = view(row)
    bounds = sentence_bounds(source["text"], part["location"], part["quote"])
    location, quote = bounded_excerpt(part["location"], part["quote"], bounds)
    if plan.get("gap_id"):
        from .home_gaps import safe_hit

        if not safe_hit({"title": source["title"], "quote": quote}):
            fail(409, "passage_changed")
    pair = _cloze(plan["topic"], quote)
    if not pair or part["source"] != source["id"]:
        fail(409, "passage_changed")
    citation = {
        "source_id": source["id"],
        "version": source["version"],
        "title": source["title"],
        "quote": quote,
        "location": home_library.coverage_location(
            location, source.get("source_type"), source.get("partial")
        ),
    }
    return plan, pair, citation


def _feedback(s, item):
    plan, (lead, answer), citation = _live_question(s, item)
    evidence = [citation]
    relation = "目前只有一份可对照的出处。"
    # Prefer two accounts of the same property. Divergence is a reason to check
    # scope or date, never a vote on which claim is true.
    other = None
    original = copy_key(citation["quote"])
    for hit in _hits(s, plan):
        if hit["id"] == citation["source_id"] or copy_key(hit["quote"]) == original:
            continue
        pair = _cloze(plan["topic"], hit["quote"])
        if not pair:
            continue
        if _key(lead) == _key(pair[0]):
            other = hit
            relation = (
                f"两份资料对「{lead}」的表述一致，仍需核对适用范围。"
                if answer_key(answer) == answer_key(pair[1])
                else f"两份资料对「{lead}」有差异。请核对版本、时间和适用条件。"
            )
            break
        if other is None:
            other = hit
            relation = (
                f"同一方向的两个要点是「{lead}{answer}」和「{pair[0]}{pair[1]}」。"
            )
    if other:
        evidence.append({**other, "source_id": other["id"]})
    return {"expected": answer, "relation": relation, "evidence": evidence}


def _overview(s, space):
    prefs = lifecycle.check_enabled(s)
    row = _plan(s, space)
    plan = view(row) if row else None
    tools = policy(s, space)["tools"]
    permitted = _TOOLS.issubset(tools)
    ready = (
        permitted
        and prefs.autonomous
        and prefs.auto_learn
        and prefs.daily_limit > 0
        and "read" in prefs.activities
        and prefs.interests.get("read", 3) > 0
        and (not plan or not plan["collect"] or "import" in tools)
    )
    cards = []
    if plan and permitted:
        cards, _ = _deck(s, plan)
        cards.sort(key=lambda c: datetime.fromisoformat(c["due"]))
    clock = _now()
    due = [c for c in cards if datetime.fromisoformat(c["due"]) <= clock]
    question = None
    if due and plan["enabled"]:
        card = due[0]
        _, (lead, answer), citation = _live_question(s, card)
        title = citation["title"]
        # Two sources may disagree. Identify the expected source without giving away the answer.
        clue = "资料" if _key(answer) in _key(title) else "《" + title + "》"
        question = {
            "id": card["id"],
            "revision": card["revision"],
            "prompt": lead + " ____",
            "source": f"{clue} · 第 {citation['version']} 版",
        }
    return {
        "plan": {
            k: plan[k]
            for k in (
                "id",
                "revision",
                "topic",
                "collect",
                "enabled",
                "last_at",
                "last_result",
            )
        }
        if plan
        else None,
        "ready": ready,
        "progress": {
            "total": len(cards),
            "due": len(due),
            "attempts": sum(c["attempts"] for c in cards),
            "correct": sum(c["correct"] for c in cards),
            "next_due": cards[0]["due"] if cards else None,
        },
        "question": question,
        "reviewed": [
            {k: c[k] for k in ("id", "due", "attempts", "correct", "streak")}
            for c in cards
            if c["attempts"] and c not in due
        ],
    }


def _owns_activity(activity, plan):
    if not activity or activity.kind != "home_activity" or activity.scope != "owner":
        return False
    receipt = view(activity)
    return (
        activity.status == "running"
        and receipt.get("action") == "study"
        and receipt.get("study_plan_id") == plan["id"]
        and receipt.get("space") == plan["space"]
    )


def stop_direction(db, s, row, *, remove=False):
    if row.kind != "home_study" or row.scope != "owner" or row.status != "active":
        return
    data = view(row)
    if data.get("activity_id"):
        activity = s.get(Record, data["activity_id"])
        if _owns_activity(activity, data):
            lifecycle._change(activity, "cancelled", verification="home_stopped")
    # Existing manual tasks are never adopted or paused by a study direction.
    for task_id in data.get("task_ids", []):
        task = s.get(Record, task_id)
        if (
            task
            and task.kind == "home_task"
            and task.scope == "owner"
            and view(task).get("study_plan_id") == row.id
            and view(task).get("space") == data["space"]
            and view(task).get("kind") == "learn"
            and task.status in ("queued", "running")
        ):
            home_tasks._transition(db, s, task, "pause", "paused", code="home_stopped")
    lifecycle._change(row, "active", enabled=False, activity_id=None, task_ids=[])
    if remove:
        if data.get("gap_id"):
            from .home_gaps import ignored

            ignored(s, data["gap_id"])
        for card in s.scalars(records("home_recall", data["space"])):
            if view(card).get("plan_id") != row.id:
                continue
            card.status = "revoked"
            card.revision += 1
            card.payload = json.dumps({"space": data["space"]})
        row.status = "revoked"
        row.payload = json.dumps({"space": data["space"]})


def _edit(home, s, space, revision, *, body=None, remove=False):
    lifecycle.check_enabled(s)
    row = _plan(s, space)
    if revision != (row.revision if row else 0):
        fail(409, "revision_conflict")
    if body:
        _guard(s, space, body.collect)
        if not set(home_library.terms(body.topic)):
            fail(422, "invalid_topic")
        if row and (view(row)["topic"] != body.topic or (view(row).get("gap_id") and body.collect)):
            stop_direction(home.db, s, row, remove=True)
            row = None
        if row:
            lifecycle._change(row, "active", enabled=True, collect=body.collect)
        else:
            # Old browser tabs cannot pause/delete a different direction in this space.
            previous = s.scalar(
                select(Record.revision)
                .where(
                    Record.scope == "owner",
                    Record.kind == "home_study",
                    text("payload::jsonb->>'space'=:space").bindparams(space=space),
                )
                .order_by(Record.revision.desc())
                .limit(1)
            )
            row = home.db.add(
                s,
                "owner",
                "home_study",
                {
                    "space": space,
                    "topic": body.topic,
                    "enabled": True,
                    "collect": body.collect,
                    "activity_id": None,
                    "task_ids": [],
                    "skipped": [],
                    "last_at": None,
                    "last_result": "",
                },
            )
            row.revision = (previous or 0) + 1
    elif row:
        if remove and not view(row).get("gap_id"):
            from .home_gaps import dismiss_matching

            dismiss_matching(s, view(row))
        stop_direction(home.db, s, row, remove=remove)
    home.db.emit(s, "owner", "home.study_changed", {"space": space})
    return {"revision": row.revision if row and not remove else 0}


def study_routes(home, owner):
    def private(response: Response):
        response.headers["Cache-Control"] = "private, no-store"

    router = APIRouter(
        prefix="/home/study", dependencies=[Depends(owner), Depends(private)]
    )

    @router.get("/{space}")
    def listing(space: Space):
        with home.db.tx() as s:
            return _overview(s, space)

    @router.put("/{space}")
    def configure(space: Space, body: Direction):
        with home.db.tx() as s:
            return _edit(home, s, space, body.revision, body=body)

    @router.post("/{space}/pause")
    def pause(space: Space, body: Revision):
        with home.db.tx() as s:
            return _edit(home, s, space, body.revision)

    @router.delete("/{space}")
    def remove(space: Space, revision: int):
        with home.db.tx() as s:
            return _edit(home, s, space, revision, remove=True)

    def card(s, space, body):
        _guard(s, space)
        row = s.scalar(_cards(s, space).where(Record.id == str(body.id)))
        if not row:
            fail(404, "knowledge_not_found")
        return row

    @router.post("/{space}/evidence")
    def evidence(space: Space, body: Reference):
        with home.db.tx() as s:
            item = view(card(s, space, body))
            if not item["attempts"] or datetime.fromisoformat(item["due"]) <= _now():
                fail(409, "recall_due")
            return _feedback(s, item)

    @router.post("/{space}/answer")
    def answer(space: Space, body: Answer):
        with home.db.tx() as s:
            row = card(s, space, body)
            item = view(row)
            clock = _now()
            if row.revision != body.revision or not view(_plan(s, space))["enabled"]:
                fail(409, "revision_conflict")
            if datetime.fromisoformat(item["due"]) > clock:
                fail(409, "review_not_due")
            correction = _feedback(s, item)
            correct = answer_key(body.answer) == answer_key(correction["expected"])
            streak = item["streak"] + 1 if correct else 0
            wait = (
                timedelta(days=DAYS[min(streak, len(DAYS)) - 1])
                if correct
                else timedelta(minutes=10)
            )
            due = (clock + wait).isoformat()
            lifecycle._change(
                row,
                "active",
                due=due,
                streak=streak,
                attempts=item["attempts"] + 1,
                correct=item["correct"] + int(correct),
            )
            return {**correction, "correct": correct, "next_due": due, "streak": streak}

    return router


def _checkpoint(plan, **values):
    # Keep the owner's optimistic configuration revision stable during background
    # checkpoints. In particular the stop button must still work during extraction.
    plan.payload = json.dumps(
        {**json.loads(plan.payload), **values}, ensure_ascii=False
    )


def _question_key(topic, quote):
    pair = _cloze(topic, quote)
    return (_key(pair[0]), answer_key(pair[1])) if pair else None


def _deck(s, info):
    """Skip unusable legacy cards without hiding the next question or using a slot."""
    cards = [view(row) for row in s.scalars(_cards(s, info["space"]))]
    if not cards:
        return [], {None}
    passages = {
        row.id: view(row)
        for row in s.scalars(
            select(Record).where(
                Record.scope == "owner",
                Record.kind == "home_passage",
                Record.status == "active",
                Record.id.in_([card["passage_id"] for card in cards]),
            )
        )
    }
    valid, used = [], {None}
    for card in cards:
        part = passages.get(card["passage_id"])
        if not part or part["source"] != card["source_ids"][0]:
            continue
        _, quote = home_library.complete_excerpt(s, part)
        key = _question_key(info["topic"], quote)
        if key:
            valid.append(card)
            used.add(key)
            if len(valid) == LIMIT:
                break
    return valid, used


def _candidate(s, info, cards, used):
    seen = {card["source_ids"][0] for card in cards}
    for hit in _hits(s, info, include_passage_id=True):
        if hit["id"] not in seen and _question_key(info["topic"], hit["quote"]) not in used:
            return hit["id"], hit["passage_id"]
    return None


def _learn(db, s, plan, source_id, passage_id, current):
    info = view(plan)
    space = info["space"]
    existing = s.scalar(
        home_tasks._tasks()
        .where(text("payload::jsonb->>'knowledge_id'=:kid").bindparams(kid=source_id))
        .limit(1)
    )
    # Gap discovery is authorized for recall from indexed passages only.
    if not existing and not info.get("gap_id"):
        job = home_tasks.enqueue_learning(db, s, source_id, space)
        task = s.get(Record, job["id"])
        _checkpoint(task, study_plan_id=plan.id)
        _checkpoint(plan, task_ids=[*info["task_ids"], task.id][-LIMIT:])
    if passage_id:
        db.add(
            s,
            "owner",
            "home_recall",
            {
                "space": space,
                "plan_id": plan.id,
                "source_ids": [source_id],
                "passage_id": passage_id,
                "due": current.isoformat(),
                "attempts": 0,
                "correct": 0,
                "streak": 0,
            },
        )


def _finish(db, s, plan, activity, result, skip=None):
    ok = result in ("studied", "collected", "indexed")
    if skip:
        _checkpoint(plan, skipped=[*view(plan)["skipped"], skip][-200:])
    _checkpoint(plan, activity_id=None, last_result=result)
    lifecycle._change(
        activity,
        "completed" if ok else "blocked",
        verification="source_indexed" if ok else result,
        summary="已处理一份研读资料。"
        if ok
        else "未收录本次研读资料，请查看空间中的研读方向。",
        finished_at=_now().isoformat(),
    )
    db.emit(
        s,
        "owner",
        "home.activity_finished",
        {"id": activity.id, "status": activity.status},
    )
    return {"id": activity.id, "result": result}


def _reserve(home, current):
    from .home_gaps import activate

    with home.db.tx() as s:
        activate(home, s, current)
        plans = s.scalars(lifecycle._rows("home_study", "active").limit(3)).all()
        for plan in sorted(plans, key=lambda p: view(p)["last_at"] or ""):
            info = view(plan)
            space = info["space"]
            if not info["enabled"] or not _TOOLS.issubset(policy(s, space)["tools"]):
                continue
            allowed = home_explore._eligible(
                s,
                current,
                "read",
                None,
                None,
                directed_space=space,
                collect=info["collect"],
            )
            if not allowed or lifecycle._stale(s, home.db, current):
                continue
            cards, used = _deck(s, info)
            if len(cards) >= LIMIT:
                continue
            candidate = _candidate(s, info, cards, used)
            if not candidate:
                if not info["collect"]:
                    continue
                shelf = {
                    key: source
                    for key, source in home._sources(space).items()
                    if key not in info["skipped"]
                    and source["kind"] == "read"
                    and all(
                        word in _key(source["title"])
                        for word in _key(info["topic"]).split()
                    )
                }
                choice = home_explore._select(s, ["read"], shelf, space=space)
                if not choice or choice[2]:
                    continue
                key = choice[1]
            activity = home.db.add(
                s,
                "owner",
                "home_activity",
                {
                    "activity": "read",
                    "action": "study",
                    "space": space,
                    "autonomous": True,
                    "study_plan_id": plan.id,
                    "reason": "按已启用的方向研读当前空间资料。",
                },
                "running",
            )
            activity.created_at = current.isoformat()
            _checkpoint(
                plan,
                activity_id=activity.id,
                last_at=current.isoformat(),
                last_result="running",
            )
            if candidate:
                _learn(home.db, s, plan, *candidate, current)
                return _finish(home.db, s, plan, activity, "studied")
            return {
                "plan": view(plan),
                "settings": allowed[0].revision,
                "key": key,
                "source": shelf[key],
                "policy": policy(s, space)["revision"],
            }
    return None


def _check(s, pending):
    info = pending["plan"]
    space = info["space"]
    plan = _plan(s, space)
    activity = s.get(Record, info["activity_id"])
    prefs = lifecycle.check_enabled(s)
    if (
        not plan
        or plan.id != info["id"]
        or plan.revision != info["revision"]
        or not view(plan)["enabled"]
        or not view(plan)["collect"]
        or view(plan)["activity_id"] != info["activity_id"]
        or not _owns_activity(activity, info)
        or prefs.revision != pending["settings"]
        or policy(s, space)["revision"] != pending["policy"]
        or home_explore._known(s, [pending["key"]], space=space)
    ):
        fail(409, "home_stopped")
    _guard(s, space, collect=True)
    return plan, activity


def study_tick(home, current=None):
    """Advance one space by one source. Slow local extraction is outside the writer lock."""
    clock = (current or _now()).astimezone(UTC)
    pending = _reserve(home, clock)
    if not pending or "result" in pending:
        return pending
    info = pending["plan"]
    space, source, key = info["space"], pending["source"], pending["key"]

    def check_live():
        with home.db.sessions() as s:
            _check(s, pending)

    try:
        check_live()
        home_explore.check_resources(home)
        result = home_explore.extract_local(home, source, check_live)
        digest = hashlib.sha256(result["text"].encode()).hexdigest()
        with home.db.tx() as s:
            plan, activity = _check(s, pending)
            duplicate = s.scalar(
                text("""
                SELECT 1 FROM records WHERE scope='owner' AND kind='home_knowledge'
                AND COALESCE(payload::jsonb->>'space','life')=:space
                AND payload::jsonb->>'sha256'=:digest LIMIT 1
            """),
                {"space": space, "digest": digest},
            )
            if duplicate:
                return _finish(home.db, s, plan, activity, "duplicate", key)
            item = home_library.put(
                home.db,
                s,
                source["title"][:160],
                result["text"],
                source_key=key,
                segments=result["segments"],
                kind="read",
                space=space,
            )
            _, used = _deck(s, info)
            pieces = home_library.passages(result["text"], result["segments"])
            passage = None
            for index, (location, quote) in enumerate(islice(pieces, 60)):
                left, right, _ = sentence_bounds(result["text"], location, quote)
                if _question_key(info["topic"], quote[left:right]) not in used:
                    passage = f"{item['id']}:{index:06}"
                    break
            _learn(home.db, s, plan, item["id"], passage, clock)
            return _finish(
                home.db, s, plan, activity, "collected" if passage else "indexed"
            )
    except (HTTPException, ValueError, OSError) as exc:
        code = (
            exc.detail if isinstance(exc, HTTPException) else "home_source_unavailable"
        )
        with home.db.tx() as s:
            activity = s.get(Record, info["activity_id"])
            plan = _plan(s, space)
            if not _owns_activity(activity, info):
                return None
            if (
                plan
                and plan.id == info["id"]
                and plan.revision == info["revision"]
                and view(plan)["activity_id"] == activity.id
            ):
                skip = (
                    key
                    if code in ("book_extract_failed", "invalid_knowledge")
                    else None
                )
                return _finish(home.db, s, plan, activity, code, skip)
            lifecycle._change(activity, "cancelled", verification="home_stopped")
        return None
