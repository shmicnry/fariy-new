"""Local pacing for voluntary owner contact. No profile or chat excerpts are stored."""
from __future__ import annotations

import json
from datetime import timedelta

from . import initiative as contact
from .contact_availability import busy_until
from .store import Record


DEFAULT_DELAY = 180


def pause(s, current):
    if busy_until(s, current):
        return "busy"
    # Read only a bounded recent history. A withdrawn message still counts for
    # loop prevention, but its contents cannot make Fairy more talkative.
    since = (current - timedelta(days=14)).isoformat()
    attempts = s.scalars(contact._latest(contact._records(
        "initiative_attempt", Record.created_at >= since,
    )).limit(12)).all()
    if not attempts:
        return None
    last = contact._instant(attempts[0].created_at)
    elapsed = current - last
    if elapsed < timedelta(minutes=30):
        return "cooldown"

    # Both timestamps are assigned by the same dispatch transaction, including
    # pre-upgrade attempts. Do not add identifying information to the ledger.
    turns = s.scalars(contact._records(
        "turn", Record.status == "completed", Record.created_at.in_([a.created_at for a in attempts]),
        contact.DATA["model_route"]["provider"].astext == "initiative",
    ))
    sent = {row.id: row for row in turns}
    latest = next((row for row in sent.values() if row.created_at == attempts[0].created_at), None)
    sid = json.loads(latest.payload)["session_id"] if latest else None
    answered = set()
    active_days = set()
    resumed = False
    suppressed = contact._suppressed(s)
    history = contact._owner_turns().where(
        Record.created_at > attempts[-1].created_at, Record.created_at <= current.isoformat(),
    ).limit(48)
    for row in s.scalars(history):
        data = json.loads(row.payload)
        refs = sent.keys() & set(data.get("source_ids", []))
        if not refs and (row.created_at <= attempts[0].created_at or resumed):
            continue
        if (data.get("call_only") or data.get("retried_by")
                or not contact.eligible_owner_statement(s, row, suppressed)):
            continue
        topic = data.get("session_id") or "legacy"
        if row.created_at > attempts[0].created_at and (sid is None or topic == sid or elapsed >= timedelta(days=1)):
            resumed = True
        for rid in refs - answered:
            origin = sent[rid]
            if (origin.created_at < row.created_at and rid not in suppressed
                    and json.loads(origin.payload)["session_id"] == topic
                    and contact._visible_contact(s, origin)):
                answered.add(rid)
                active_days.add(contact._instant(row.created_at).astimezone(contact.ZONE).date())

    if not resumed:
        return "unanswered"
    # A same-topic return is weaker evidence than replying to the actual
    # invitation. Responses on different days matter more than a single burst.
    delay = DEFAULT_DELAY
    if latest and latest.id in answered:
        delay = max(45, 105 - 15 * len(active_days))
    feedback = contact._records(
        "initiative_feedback", contact.DATA["choice"].astext == "snooze_today",
        Record.created_at.between((current - timedelta(days=7)).isoformat(), current.isoformat()),
    ).limit(4)
    for row in s.scalars(contact._latest(feedback)):
        days = (current - contact._instant(row.created_at)).days
        delay += max(0, 7 - days) * 10
    return "cooldown" if elapsed < timedelta(minutes=delay) else None
