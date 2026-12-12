"""Owner-followed topics. Render citations live and persist only the latest reference set."""

from __future__ import annotations

import json
import unicodedata
from datetime import UTC, datetime, timedelta
from typing import get_args
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import text

from .home import check_enabled, host_active
from .home_research import research
from .home_spaces import Space, policy, records, require_tool
from .service import fail
from .store import Record, view

LIMIT = 50


class Follow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    topic: str = Field(min_length=1, max_length=120)

    @field_validator("topic")
    @classmethod
    def normalize(cls, value):
        name = unicodedata.normalize("NFKC", value).strip()
        if len(name) > 120 or not name.isprintable() or not any(c.isalnum() for c in name):
            raise ValueError("invalid_topic")
        return name


def _topics(space):
    return records("home_wiki", space)


def _require(s, space):
    check_enabled(s)
    require_tool(s, space, "search")


def _topic(s, space, rid):
    row = s.scalar(_topics(space).where(Record.id == str(rid)))
    if not row:
        fail(404, "topic_not_found")
    return row


def _public(row):
    data = view(row)
    return {
        key: data[key]
        for key in (
            "id",
            "topic",
            "space",
            "revision",
            "current_revision",
            "checked_at",
            "changed_at",
            "dirty",
        )
    }


def dirty(s, space):
    """Called in the same transaction as a source change, including withdrawal."""
    for row in s.scalars(_topics(space).where(text("payload::jsonb->>'dirty' = 'false'"))):
        data = json.loads(row.payload)
        data.update(dirty=True, source_ids=[])
        row.payload = json.dumps(data, ensure_ascii=False)


def _live(s, space, name):
    # Never expand the subscription to another space, even if the owner has shared a source.
    return research(s, name, mode="wiki", space=space, limit=10)["wiki"]


def _check(home, s, row, current):
    data = json.loads(row.payload)
    page = _live(s, data["space"], data["topic"])
    previous = data.get("current_revision")
    changed = previous != page["revision"]
    data.update(
        current_revision=page["revision"],
        dirty=False,
        checked_at=current.isoformat(),
        source_ids=[item["source_id"] for item in page["sections"]],
    )
    if changed:
        data["changed_at"] = data["checked_at"]
        if previous is not None:
            row.revision += 1
        home.db.emit(
            s,
            "owner",
            "home.wiki_changed",
            {
                "id": row.id,
                "space": data["space"],
                "revision": row.revision,
            },
        )
    row.payload = json.dumps(data, ensure_ascii=False)
    return changed


def refresh_due(home, current=None):
    """Process one pending subscription. A daily check covers missed change signals."""
    clock = (current or datetime.now(UTC)).astimezone(UTC)
    cutoff = (clock - timedelta(days=1)).isoformat()
    with home.db.tx() as s:
        if not host_active(s):
            return None
        candidates = []
        for space in get_args(Space):
            if "search" not in policy(s, space)["tools"]:
                continue
            row = s.scalar(
                _topics(space)
                .where(
                    text(
                        "(payload::jsonb->>'dirty' = 'true' OR payload::jsonb->>'checked_at' <= :cutoff)"
                    ).bindparams(cutoff=cutoff)
                )
                .order_by(text("payload::jsonb->>'checked_at'"), Record.id)
                .limit(1)
            )
            if row:
                candidates.append(row)
        if not candidates:
            return None
        row = min(candidates, key=lambda item: (view(item)["checked_at"], item.id))
        _require(s, view(row)["space"])
        if _check(home, s, row, clock):
            return {"id": row.id, "revision": row.revision, "status": "updated"}
        return None


def wiki_routes(home, owner):
    def private(response: Response):
        response.headers["Cache-Control"] = "private, no-store"

    router = APIRouter(prefix="/home/wiki/{space}", dependencies=[Depends(owner), Depends(private)])

    @router.get("")
    def listing(space: Space):
        with home.db.sessions() as s:
            _require(s, space)
            rows = _topics(space).order_by(Record.created_at.desc()).limit(LIMIT)
            return {"topics": [_public(row) for row in s.scalars(rows)]}

    @router.post("")
    def follow(space: Space, body: Follow):
        with home.db.tx() as s:
            _require(s, space)
            rows = s.scalars(_topics(space).limit(LIMIT)).all()
            for row in rows:
                if view(row)["topic"].casefold() == body.topic.casefold():
                    return _public(row)
            if len(rows) >= LIMIT:
                fail(409, "wiki_topic_limit")
            row = home.db.add(s, "owner", "home_wiki", {"topic": body.topic, "space": space})
            _check(home, s, row, datetime.now(UTC))
            return _public(row)

    @router.get("/{rid}")
    def detail(space: Space, rid: UUID):
        with home.db.tx() as s:
            _require(s, space)
            row = _topic(s, space, rid)
            item = _public(row)
            page = _live(s, space, item["topic"])
            return {
                **item,
                "previous_revision": item["current_revision"],
                "current_revision": page["revision"],
                "sections": page["sections"],
            }

    @router.delete("/{rid}")
    def remove(space: Space, rid: UUID):
        with home.db.tx() as s:
            _require(s, space)
            row = _topic(s, space, rid)
            s.delete(row)
            home.db.emit(s, "owner", "home.wiki_unfollowed", {"id": row.id, "space": space})
            return {"removed": row.id}

    return router
