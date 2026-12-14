"""Project explicitly requested reminders into the originating chat at delivery time."""

import json
from collections import defaultdict

from sqlalchemy import select, text

from .initiative import _suppressed
from .store import Record


def _chat_origins(session, card_ids):
    # Resolve the existing receipt links in one pass, including pre-upgrade cards.
    # A card made in the manager has no such receipt and stays notification-only.
    origins = defaultdict(list)
    rows = session.scalars(select(Record).where(
        Record.scope == "owner", Record.kind == "turn", Record.status == "completed",
        Record.payload.contains('"card_id"'),
        text("payload::jsonb#>>'{reminder,card_id}' = ANY(:ids)").bindparams(ids=card_ids),
        text("payload::jsonb#>>'{reminder,state}' IN ('created', 'rescheduled')"),
    ))
    for row in rows:
        data = json.loads(row.payload)
        origins[data["reminder"]["card_id"]].append((row, data))
    return origins


def _destination(service, session, card, payload, origins, suppressed):
    """Never fall back to another topic or to a previous receipt hidden by the owner."""
    chat_revision = payload.get("chat_revision", card.revision)
    original = current = False
    topic = None
    sources = {card.id}
    for row, data in origins:
        sid = data.get("session_id") or "legacy"
        receipt = data["reminder"]
        if not data.get("evidence_id") or (topic is not None and topic != sid):
            return None
        topic = sid
        original = original or receipt["state"] == "created"
        if receipt.get("card_revision", 1) == chat_revision:
            if (current or receipt.get("subtype", "reminder") != payload["subtype"]
                    or (receipt.get("title") or "")[:160] != payload.get("title")
                    or (chat_revision == card.revision and receipt.get("remind_at") != payload["remind_at"])):
                return None
            current = True
        sources.update((row.id, data["evidence_id"]))
    if not original or not current:
        return None
    # A date and a time may have been supplied in separate clarification turns.
    # Include the whole draft chain for revocation, without following unrelated
    # dialogue or memories used in answering an earlier referenced statement.
    unchecked = sources.copy()
    while unchecked:
        source_id = unchecked.pop()
        source = session.get(Record, source_id)
        if (source_id in suppressed or not source or source.scope != "owner" or not service.source_eligible(source)
                or not service.turn_source_visible(session, source)):
            return None
        if source.kind != "turn":
            continue
        data = json.loads(source.payload)
        if (data.get("owner_chat") is not True or data.get("call_only")
                or (data.get("session_id") or "legacy") != topic):
            return None
        if data.get("reminder"):
            earlier = set(data.get("source_ids", [])) - sources
            unchecked.update(earlier)
            sources.update(earlier)
    return topic, sorted(sources)


def deliver_chat_reminders(service, session, due, instant):
    """Run inside the worker's owner transaction, alongside the once-only notification."""
    if not due:
        return
    origins = _chat_origins(session, [card.id for card, _ in due])
    suppressed = _suppressed(session)
    for card, payload in due:
        target = _destination(service, session, card, payload, origins[card.id], suppressed)
        if not target:
            continue
        sid, sources = target
        if payload.get("subtype") == "anniversary":
            reply = f"今天是你记下的「{payload['title']}」。"
        else:
            reply = "到点啦，该起床了。" if payload.get("wake_up") else f"到时间啦，记得{payload['title']}。"
        # This is a delivery of a saved card, not an input, model reply or initiative.
        turn = service.db.add(session, "owner", "turn", {
            "session_id": sid, "text": "", "hidden_roles": ["user"], "reply": reply,
            "model_route": {"provider": "reminder_due", "cloud_used": False},
            "reminder": {"state": "due", "card_id": card.id, "card_revision": card.revision},
            "source_ids": sources, "routing": "local_only", "generation": 1, "finished_at": instant,
        }, "completed")
        turn.created_at = instant
        payload["due_turn_id"] = turn.id
        service.db.emit(session, "owner", "turn.completed", {"turn_id": turn.id, "action_executed": False})
