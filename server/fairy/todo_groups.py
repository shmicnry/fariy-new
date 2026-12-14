"""Ordered owner receipts. A group never owns copies of the underlying tasks."""
import json
from datetime import datetime, timedelta, timezone

from .service import fail
from .store import view

LIMIT = 50


def item(card_id, revision, title, stamp, state, status="active"):
    return {"card_id": card_id, "card_revision": revision, "title": title,
            "remind_at": stamp, "state": state, "status": status, "subtype": "todo"}


def receipt(cards, state):
    items = []
    for row in cards:
        data = json.loads(row.payload)
        items.append(item(row.id, row.revision, data["title"], data.get("remind_at"), state, row.status))
    return {"items": items, "state": state, "subtype": "todo"}


def create(service, session, tasks):
    cards = []
    for title, stamp in tasks:
        payload = service.card_payload(title, title, "todo", stamp)
        cards.append(service._add_card(session, payload))
    return receipt(cards, "created")


def snooze(service, items, minutes, key):
    """All selected rows get exactly the same instant, even at a minute boundary."""
    body = {"kind": "snooze_todos", "items": items, "minutes": minutes}
    if len({ref["id"] for ref in items}) != len(items):
        fail(422, "duplicate_todo")
    with service.db.tx() as session:
        cached = service.replay(session, key, body)
        if cached is not None:
            return cached
        for ref in items:
            row = service.get(session, ref["id"], "card")
            if json.loads(row.payload).get("subtype") != "todo":
                fail(422, "todo_required")
            if row.status != "active" or row.revision != ref["revision"]:
                fail(409, "revision_conflict")
        stamp = datetime.now(timezone.utc) + timedelta(minutes=minutes)
        result = [view(service._apply_response(session, ref["id"], ref["revision"], "snooze",
                                               scheduled_at=stamp)) for ref in items]
        service.remember_result(session, key, body, result)
        return result
