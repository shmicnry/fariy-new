"""Read-only attention projection over the owner's current evidence and work."""

from collections import defaultdict
from contextlib import nullcontext
import json
from typing import Any, Literal

from pydantic import BaseModel
from sqlalchemy import Text, cast, or_, select, text
from sqlalchemy.dialects.postgresql import JSONB

from .embodiment import Body
from .seeds import project_seeds
from .practice import observations
from .store import Record, view


class MindFlow(BaseModel):
    source_ids: list[str]
    related_memory_ids: list[str]
    seed_ids: list[str]
    next_step: Literal["inspect_turn", "inspect_goal", "practice", "review"]


class MindFocus(BaseModel):
    node_id: str
    kind: Literal["pending_turn", "active_goal", "practice_course", "review_course"]
    reason: str
    flow: MindFlow


class Attention(BaseModel):
    focus: MindFocus | None
    alternatives: list[MindFocus]


class MindSource(BaseModel):
    id: str
    kind: Literal["evidence", "material"]
    title: str


class TendencySeed(BaseModel):
    id: str
    kind: Literal["tendency_seed"]
    basis: Literal["repeated_reviewed_statement"]
    subject: Literal["owner", "assistant"]
    statement: str
    memory_count: int
    source_count: int
    memory_ids: list[str]
    source_ids: list[str]


class PracticeDecision(BaseModel):
    mode: Literal["learn", "frozen"]
    focus: str
    deferred: str
    choice: str
    risk: float
    examples: int


class TurnDecision(BaseModel):
    turn_id: str
    focus: str
    practice: PracticeDecision | None
    cognition: dict[str, Any] | None = None
    feedback_status: Literal["active", "deleted", "invalidated"] | None


class PracticeObservation(BaseModel):
    id: str
    revision: int
    turn_id: str
    created_at: str
    outcome: Literal["encouraging", "mocking"]
    prediction: float


class CapabilityInfo(BaseModel):
    key: str
    label: str
    state: str
    detail: str
    related: list[str]


class TaskInfo(BaseModel):
    goal: str
    state: str
    next_step: str
    updated_at: str


class OverviewItem(BaseModel):
    kind: Literal["goal", "delivery", "review"]
    title: str
    state: str
    detail: str
    next_step: str


class MethodInfo(BaseModel):
    id: str
    revision: int
    goal: str
    method: str
    successes: int
    failures: int
    trials: int
    matches: int
    state: str
    detail: str


class Judgment(BaseModel):
    focus: str
    approach: str
    basis: list[str]
    uncertainty: str
    next_step: str
    seed_ids: list[str]


class DecisionInfo(BaseModel):
    kind: Literal["read", "compare", "search", "format", "review"]
    state: Literal["verified", "partial", "blocked", "disputed"]
    steps: list[Literal["check", "read", "verify", "compute", "search", "format", "context", "observe", "correct", "restricted", "desktop"]]
    fallback: bool
    learned: bool
    continued: bool


class Awareness(BaseModel):
    decisions: list[DecisionInfo] = []
    judgment: Judgment | None = None
    methods: list[MethodInfo]
    overview: list[OverviewItem]
    owner: list[str]
    capabilities: list[CapabilityInfo]
    environment: list[str]
    tasks: list[TaskInfo]
    experiences: list[str]


class CognitionSnapshot(BaseModel):
    file_overview: dict[str, int] | None = None
    awareness: Awareness | None = None
    embodiment: Body | None = None
    memories: list[dict[str, Any]]
    courses: list[dict[str, Any]]
    pending_turns: list[dict[str, Any]]
    goals: list[dict[str, Any]]
    sources: list[MindSource]
    seeds: list[TendencySeed]
    attention: Attention
    layers: list[str]
    projection_only: Literal[True]
    last_decision: TurnDecision | None = None
    last_practice: TurnDecision | None = None
    practice_observations: list[PracticeObservation]


def _dependencies(session, records):
    """Batch-load only referenced records. Original document bodies stay in the DB."""
    refs = set()
    for row in records:
        data = json.loads(row.payload)
        refs.update(data.get("source_ids", []))
        if row.kind == "goal" and data.get("candidate_id"):
            refs.add(data["candidate_id"])

    found = {}
    visited = set()
    payload = cast(cast(Record.payload, JSONB).op("-")("text"), Text).label("payload")
    while refs:
        ids = sorted(refs - visited)
        visited.update(ids)
        refs.clear()
        for start in range(0, len(ids), 500):
            rows = session.execute(select(Record.id, Record.kind, Record.status, payload).where(
                Record.scope == "owner", Record.id.in_(ids[start:start + 500])
            ))
            for row in rows:
                data = json.loads(row.payload)
                found[row.id] = (row, data)
                refs.update(data.get("source_ids", []))
    return found


def cognition_snapshot(service, *, file_session=None):
    with (service.db.sessions() if file_session is None else nullcontext(file_session)) as session:
        if file_session is None:
            session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        records = session.scalars(select(Record).where(
            Record.scope == "owner",
            Record.status.not_in(("deleted", "invalidated")),
            or_(Record.kind.in_(("memory", "course", "goal")),
                (Record.kind == "turn") & (Record.status == "pending")),
        ).order_by(Record.created_at, Record.id)).all()
        suppressed = set(json.loads(service.policy(session).payload)["suppressed_source_ids"])
        dependencies = _dependencies(session, records)
        resolved = {}

        def originals(ref, path):
            if ref in resolved:
                return resolved[ref]
            if ref in path or ref in suppressed or ref not in dependencies:
                return None
            row, data = dependencies[ref]
            if not service.source_eligible(row):
                return None
            # These are the persisted provenance chains used by courses, conflict
            # goals and quiz reviews. Unrecognized or broken chains fail closed.
            if row.kind in ("evidence", "material") and row.status == "active":
                result = (ref,)
            elif row.kind in ("course", "world_claim", "quiz", "assessment_attempt"):
                result = trace(data.get("source_ids", []), path | {ref})
            else:
                result = None
            resolved[ref] = result
            return result

        def trace(refs, path):
            if not refs:
                return None
            leaves = {}
            for ref in refs:
                chain = originals(ref, path)
                if not chain:
                    return None
                leaves.update(dict.fromkeys(chain))
            return tuple(leaves)

        groups = {kind: [] for kind in ("memory", "course", "turn", "goal")}
        source_ids = {}
        for row in records:
            data = view(row)
            refs = data.get("source_ids", [])
            if row.id in suppressed:
                continue
            if row.kind == "memory" and (data.get("reviewed") is not True or not service.source_eligible(row)):
                continue
            if row.kind == "course" and not service.source_eligible(row):
                continue
            if row.kind == "turn" and data.get("evidence_id") not in refs:
                continue
            evidence = trace(refs, {row.id})
            if evidence is None:
                # Owner-defined topics have an approval record but no external
                # original. Show that fact without inventing a source edge.
                candidate = dependencies.get(data.get("candidate_id"))
                if not (
                    row.kind == "goal"
                    and not refs
                    and candidate
                    and candidate[0].kind == "autonomy_candidate"
                    and candidate[0].status == "active"
                    and candidate[1].get("status") == "accepted"
                    and candidate[1].get("origin") == "owner_topic"
                ):
                    continue
                evidence = ()
            data["evidence_ids"] = list(evidence)
            source_ids.update(dict.fromkeys(evidence))
            groups[row.kind].append(data)

        if file_session is not None:
            return groups, suppressed

        sources = []
        for ref in source_ids:
            row, data = dependencies[ref]
            title = data.get("title") or (
                "已登记的输入" if row.kind == "evidence" else "学习材料"
            )
            sources.append({"id": ref, "kind": row.kind, "title": title})

        seeds = project_seeds(
            session,
            service,
            groups["memory"],
            suppressed,
            visible_source_ids=set(source_ids),
        )
        completed = (
            select(Record)
            .where(
                Record.scope == "owner",
                Record.kind == "turn",
                Record.status == "completed",
            )
            .order_by(Record.created_at.desc(), Record.id.desc())
        )
        payload = cast(Record.payload, JSONB)

        def last_decision(field):
            row = session.scalar(completed.where(payload.has_key(field)).limit(1))
            if row is None or not service.turn_source_visible(session, row):
                return None
            saved = view(row)
            if saved.get("cognition"):
                refs = saved.get("source_ids", [])
                if suppressed.intersection(refs):
                    return None
                for ref in refs:
                    record = session.get(Record, ref)
                    if not service.source_eligible(record) or not service.turn_source_visible(session, record):
                        return None
            feedback = (
                session.get(Record, "practice-feedback:" + row.id)
                if saved.get("practice")
                else None
            )
            return {"turn_id": row.id, "focus": saved["focus"], "practice": saved.get("practice"),
                    "cognition": saved.get("cognition"), "feedback_status": feedback.status if feedback else None}

        return {
            "memories": groups["memory"], "courses": groups["course"],
            "pending_turns": groups["turn"], "goals": groups["goal"],
            "layers": ["perception", "workspace", "self", "consolidated"],
            "projection_only": True, "sources": sources,
            "attention": _attention(groups, seeds), "seeds": seeds,
            "last_decision": last_decision("focus"), "last_practice": last_decision("practice"),
            "practice_observations": observations(session, service),
        }


def _attention(groups, seeds):
    memories_by_source = defaultdict(list)
    for memory in reversed(groups["memory"]):
        for ref in memory["evidence_ids"]:
            memories_by_source[ref].append(memory["id"])

    prioritized = (
        ("pending_turn", "inspect_turn", groups["turn"], lambda r: True, "已登记的输入仍在等待本轮处理。"),
        ("active_goal", "inspect_goal", groups["goal"], lambda r: r["status"] == "active", "这个自主目标当前处于执行中。"),
        ("practice_course", "practice", groups["course"], lambda r: not r.get("mastered") and r.get("stage") == "needs_practice", "课程记录要求继续练习。"),
        ("review_course", "review", groups["course"], lambda r: not r.get("mastered") and r.get("stage") == "awaiting_assessment", "课程正在等待验收。"),
    )
    candidates = []
    for kind, next_step, records, matches, reason in prioritized:
        # Records are ordered oldest first by (created_at, id); use newest as tie-break.
        for record in reversed(records):
            if not matches(record):
                continue
            refs = record["evidence_ids"][:4]
            related = list(dict.fromkeys(mid for ref in refs for mid in memories_by_source[ref]))[:3]
            seed_ids = [seed["id"] for seed in seeds if set(related).intersection(seed["memory_ids"])][:3]
            candidates.append({
                "node_id": record["id"], "kind": kind, "reason": reason,
                "flow": {"next_step": next_step, "source_ids": refs,
                         "related_memory_ids": related, "seed_ids": seed_ids},
            })
            if len(candidates) == 4:
                break
        if len(candidates) == 4:
            break
    return {"focus": candidates[0] if candidates else None, "alternatives": candidates[1:]}
