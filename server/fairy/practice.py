"""One scoped simulation. Only explicit owner observations can change its prior."""

import json
import re

from sqlalchemy import cast, select
from sqlalchemy.dialects.postgresql import JSONB

from .service import fail
from .store import Record, view


def practice_mode(text):
    match = re.fullmatch(
        r"(?:开始)?羽毛球(陪练|回放)(?:[：:]球正飞向右侧，对手说「别急，下一球」。你怎么做[？?])?[。！!\s]*",
        text.strip(),
    )
    return {"陪练": "learn", "回放": "frozen"}[match[1]] if match else None


def observations(session, service):
    rows = session.scalars(
        select(Record)
        .where(
            Record.scope == "owner",
            Record.kind == "memory",
            Record.status == "active",
            Record.id.startswith("practice-feedback:"),
            cast(Record.payload, JSONB)["category"].astext == "practice_feedback",
        )
        .order_by(Record.created_at.desc(), Record.id.desc())
        .limit(32)
    )
    records = [view(row) for row in rows]
    refs = {ref for item in records for ref in item["source_ids"]}
    originals = (
        {
            r.id: r
            for r in session.scalars(
                select(Record).where(
                    Record.id.in_(refs),
                    Record.kind == "evidence",
                    Record.scope == "owner",
                )
            )
            if service.source_eligible(r)
        }
        if refs
        else {}
    )
    suppressed = set(
        json.loads(service.policy(session).payload)["suppressed_source_ids"]
    )
    return [
        item
        for item in records
        if item.get("reviewed")
        and item["source_ids"]
        and all(
            ref in originals and ref not in suppressed for ref in item["source_ids"]
        )
    ]


def decide(session, mode, service):
    history = observations(session, service)
    negative = sum(item["outcome"] == "mocking" for item in history)
    # Beta(2, 2). Recompute from distinct, still-active observations after any withdrawal.
    risk = (2 + negative) / (4 + len(history))
    clarify = risk > 0.55
    decision = {
        "mode": mode,
        "focus": "先向右接球",
        "deferred": "落地后理解对手的话",
        "choice": "澄清话意" if clarify else "继续练习",
        "risk": round(risk, 4),
        "examples": len(history),
    }
    reply = "【羽毛球模拟】球正飞向右侧，对手说「别急，下一球」。我先向右接球。"
    reply += (
        "球落地后，我问：「你是提醒我放慢节奏吗？」"
        if clarify
        else "球落地后，我点点头，准备下一球。"
    )
    return decision, reply, {item["id"]: item["revision"] for item in history}


def record_feedback(service, turn_id, outcome, key):
    body = {"op": "practice_feedback", "turn_id": turn_id, "outcome": outcome}
    with service.db.tx() as session:
        cached = service.replay(session, key, body)
        if cached is not None:
            return cached
        turn = service.get(session, turn_id, "turn")
        data = view(turn)
        if (
            turn.status != "completed"
            or (data.get("practice") or {}).get("mode") != "learn"
        ):
            fail(409, "practice_not_open_for_feedback")
        previous = session.get(Record, "practice-feedback:" + turn_id)
        if previous is not None:
            if previous.status != "active" or view(previous).get("outcome") != outcome:
                fail(409, "practice_feedback_already_recorded")
            result = view(previous)
        else:
            source = service.get(session, data["evidence_id"], "evidence")
            if not service.source_eligible(source):
                fail(409, "practice_input_unavailable")
            meaning = "鼓励" if outcome == "encouraging" else "嘲弄"
            quote = f"在这轮羽毛球模拟中，主人确认对手说「别急，下一球」是在{meaning}。"
            evidence = service.db.add(
                session,
                "owner",
                "evidence",
                {
                    "text": quote,
                    "source_type": "owner_practice_feedback",
                    "speaker": "owner",
                    "source_ids": [source.id],
                    "turn_id": turn_id,
                },
            )
            observation = service.db.add(
                session,
                "owner",
                "memory",
                {
                    "category": "practice_feedback",
                    "subject": "assistant",
                    "reviewed": True,
                    "text": quote,
                    "turn_id": turn_id,
                    "outcome": outcome,
                    "source_ids": [evidence.id],
                    "reported_by": "owner",
                    "prediction": data["practice"]["risk"],
                },
            )
            observation.id = "practice-feedback:" + turn_id
            service._snapshot_revision(session, observation)
            service.bump_policy(session)
            result = view(observation)
            service.db.emit(session, "owner", "memory.created", {"id": observation.id})
        service.remember_result(session, key, body, result)
        return result
