"""Owner-managed compartments. Sharing a version permits only explicit, read-only research."""

import json
from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text

from .service import fail
from .store import Record

Space = Literal["life", "work", "research"]
Tool = Literal["import", "search", "learn", "skills"]
FOLDERS = {"work": "工作空间", "research": "研究空间"}
DEFAULTS = {"life": "整理生活与兴趣", "work": "跟踪工作资料与决策", "research": "比对来源，验证新知识"}


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    revision: int = Field(ge=0)
    goal: str = Field(min_length=1, max_length=240, pattern=r"^[^\x00]+$")
    tools: list[Tool] = Field(max_length=4)
    chat_search: bool | None = Field(default=None, strict=True)


class Grant(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: Space
    allow: bool


def records(kind, space):
    return select(Record).where(
        Record.scope == "owner",
        Record.status == "active",
        Record.kind == kind,
        text("payload::jsonb->>'space' = :space").bindparams(space=space),
    )


def policy(s, space):
    row = s.scalar(records("home_space", space))
    data = json.loads(row.payload) if row else {
        "space": space, "goal": DEFAULTS[space], "tools": list(get_args(Tool)),
    }
    # Pre-existing spaces allowed only life lookups in chat. Never infer a
    # grant for other spaces from their ordinary owner search permission.
    enabled = data.get("chat_search", space == "life") is True and "search" in data["tools"]
    return {**data, "revision": row.revision if row else 0, "chat_search": enabled}


def require_tool(s, space, tool):
    if tool not in policy(s, space)["tools"]:
        fail(403, "space_tool_disabled")


def configure(db, s, space, body):
    row = s.scalar(records("home_space", space))
    if body.revision != (row.revision if row else 0):
        fail(409, "revision_conflict")
    old = policy(s, space)["chat_search"]
    allowed = old if body.chat_search is None else body.chat_search
    data = {
        "space": space, "goal": body.goal, "tools": sorted(set(body.tools)),
        "chat_search": allowed and "search" in body.tools,
    }
    if row:
        row.payload = json.dumps(data, ensure_ascii=False)
        row.revision += 1
    else:
        row = db.add(s, "owner", "home_space", data)
    if old and not data["chat_search"]:
        from .home_gaps import discard_chat

        discard_chat(db, s, space)
    s.info["sync_home_views"] = True
    db.emit(s, "owner", "home.space_updated", {"space": space, "revision": row.revision})
    return {**data, "revision": row.revision}


def grant(db, s, row, space, body):
    if space == body.target:
        fail(422, "same_space")
    query = records("home_grant", body.target).where(
        text("payload::jsonb->>'source' = :rid").bindparams(rid=row.id)
    )
    current = s.scalar(query)
    if current and not body.allow:
        current.status = "revoked"
        current.revision += 1
    elif not current and body.allow:
        db.add(
            s,
            "owner",
            "home_grant",
            {"space": body.target, "origin": space, "source": row.id, "source_ids": [row.id]},
        )
    db.emit(
        s, "owner", "home.grant_changed", {"id": row.id, "target": body.target, "allow": body.allow}
    )
    return body


def grants(s, space, *, outgoing=False):
    # Never copy the source text into a grant. A replacement receives a new id.
    rows = s.execute(
        text("""
        SELECT k.id, k.payload::jsonb->>'title' AS title, g.payload::jsonb->>'space' AS target,
               g.payload::jsonb->>'origin' AS origin
        FROM records g JOIN records k ON k.id=g.payload::jsonb->>'source'
        WHERE g.scope='owner' AND g.kind='home_grant' AND g.status='active'
          AND k.scope='owner' AND k.kind='home_knowledge' AND k.status='active'
          AND g.payload::jsonb->>:field = :space
        ORDER BY g.created_at DESC LIMIT 200
    """),
        {"field": "origin" if outgoing else "space", "space": space},
    ).mappings()
    return [dict(row) for row in rows]
