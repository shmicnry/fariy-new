"""Live, owner-only topic drafts. Only handwritten notes are persisted."""

import json
from html import escape

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text

from .home import check_enabled
from .home_library import coverage_location, terms
from .home_spaces import require_tool
from .service import fail
from .store import Record

TOPICS = {
    "initiative": ("主动联系", ("主动联系", "主动问候", "主动消息", "主动发起", "主动提醒", "免打扰")),
    "memory": ("记忆与遗忘", ("记忆", "遗忘", "忘记", "记住", "撤回记忆")),
}


class TopicNotes(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)
    notes: str = Field(max_length=16000)


def _notes(session, topic_id):
    check_enabled(session)
    if topic_id not in TOPICS:
        fail(404, "home_topic_not_found")
    return session.scalar(
        select(Record).where(
            Record.scope == "owner",
            Record.kind == "home_topic_notes",
            Record.status == "active",
            text("payload::jsonb->>'topic' = :topic").bindparams(topic=topic_id),
        )
    )


def _draft(session, topic_id, notes):
    require_tool(session, "life", "search")
    title, phrases = TOPICS[topic_id]
    # Narrow by indexed terms, then require an actual phrase in the passage or title.
    # Bound each source separately so one long book cannot dominate the draft.
    rows = session.execute(
        text("""
        WITH hits AS (
            SELECT p.id AS passage_id, k.id AS source_id, k.created_at,
                   k.payload::jsonb->>'title' AS title,
                   k.payload::jsonb->>'source_type' AS source_type,
                   k.payload::jsonb->'partial' AS partial,
                   CAST(k.payload::jsonb->>'version' AS int) AS version,
                   p.payload::jsonb->>'location' AS location, p.payload::jsonb->>'quote' AS quote,
                   (p.payload::jsonb->>'quote') ~ :pattern AS body_match
            FROM records p JOIN records k ON k.id=p.payload::jsonb->>'source'
            WHERE p.scope='owner' AND p.kind='home_passage' AND p.status='active'
              AND k.scope='owner' AND k.kind='home_knowledge' AND k.status='active'
              AND COALESCE(k.payload::jsonb->>'space','life') = 'life'
              AND (p.payload::jsonb->'terms') ?| CAST(:keys AS text[])
        ), ranked AS (
            SELECT *, row_number() OVER (
                PARTITION BY source_id ORDER BY body_match DESC, passage_id
            ) AS rank
            FROM hits WHERE body_match OR title ~ :pattern
        )
        SELECT source_id, title, version, passage_id, location, quote, source_type, partial
        FROM ranked WHERE rank <= 3
        ORDER BY rank, created_at DESC, source_id, passage_id LIMIT 24
        """),
        {"pattern": "|".join(phrases), "keys": sorted(set(terms(" ".join(phrases))))},
    ).mappings()
    draft = [dict(row) for row in rows]
    changes = {}
    for item in draft:
        item["location"] = coverage_location(
            item["location"], item.pop("source_type"), item.pop("partial")
        )
        version = item["version"]
        # Revocation removes earlier text. Only report version transitions and
        # current citation locations, never infer a passage-level textual diff.
        change = changes.setdefault(
            item["source_id"],
            {
                "source_id": item["source_id"],
                "title": item["title"],
                "version": version,
                "previous_version": version - 1 if version > 1 else None,
                "locations": [],
            },
        )
        change["locations"].append(item["location"])
    return {
        "id": topic_id,
        "title": title,
        "revision": notes.revision if notes else 0,
        "notes": json.loads(notes.payload)["notes"] if notes else "",
        "draft": draft,
        "changes": list(changes.values()),
    }


def _literal(value):
    # Verbatim Markdown blocks prevent links, remote images and headings in
    # an imported source from becoming part of the surrounding document.
    return "\n".join("    " + line for line in value.splitlines())


def _markdown(topic):
    lines = [f"# {topic['title']}", "## 自动草稿"]
    if not topic["draft"]:
        lines.append("当前没有可引用的资料。")
    for index, item in enumerate(topic["draft"], 1):
        title = escape(" ".join(item["title"].splitlines())).replace("[", "\\[")
        lines.extend(
            [
                f"### {index}. 《{title}》第 {item['version']} 版",
                _literal(
                    f"来源 {item['source_id']}\n片段 {item['passage_id']}\n位置 {item['location']}"
                ),
                _literal(item["quote"]),
            ]
        )
    lines.extend(["## 手写批注", _literal(topic["notes"]) if topic["notes"] else "暂无批注。"])
    return "\n\n".join(lines) + "\n"


def topic_routes(home, owner):
    def private(response: Response):
        response.headers["Cache-Control"] = "private, no-store"

    router = APIRouter(prefix="/home/topics", dependencies=[Depends(owner), Depends(private)])

    @router.get("")
    def topics():
        with home.db.sessions() as session:
            check_enabled(session)
            return [{"id": key, "title": value[0]} for key, value in TOPICS.items()]

    @router.get("/{topic_id}")
    def detail(topic_id: str):
        with home.db.sessions() as session:
            return _draft(session, topic_id, _notes(session, topic_id))

    @router.put("/{topic_id}/notes")
    def save_notes(topic_id: str, body: TopicNotes):
        with home.db.tx() as session:
            row = _notes(session, topic_id)
            if body.revision != (row.revision if row else 0):
                fail(409, "revision_conflict")
            if "\0" in body.notes:
                fail(422, "invalid_topic_notes")
            payload = {"topic": topic_id, "notes": body.notes}
            if row:
                row.payload = json.dumps(payload, ensure_ascii=False)
                row.revision += 1
            else:
                row = home.db.add(session, "owner", "home_topic_notes", payload)
            return _draft(session, topic_id, row)

    @router.get("/{topic_id}/export")
    def export(topic_id: str):
        return Response(
            _markdown(detail(topic_id)),
            media_type="text/markdown",
            headers={
                "Cache-Control": "private, no-store",
                "Content-Disposition": f'attachment; filename="fairy-{topic_id}.md"',
                "X-Content-Type-Options": "nosniff",
            },
        )

    return router
