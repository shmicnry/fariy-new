"""Session and message projections over canonical turns, including pre-session clients."""

from base64 import b64decode, urlsafe_b64encode
import gzip
import json
from datetime import datetime, timezone
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.routing import APIRoute
from starlette.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import text

from .service import fail
from .store import Record, now


def install_message_projection(connection):
    connection.execute(text("""
        CREATE OR REPLACE VIEW turn_message_projection AS
        SELECT id || '-' || m.role AS msg_id, id AS turn_id,
            coalesce(p->>'session_id','legacy') AS session_id, m.role,
            m.type, m.content, m.media_ref, m.asr_text, m.created_at,
            coalesce((p->'favorite_roles') @> jsonb_build_array(m.role), false) AS favorite
        FROM (SELECT id, created_at, payload::jsonb AS p FROM records
              WHERE scope = 'owner' AND kind = 'turn'
              AND status NOT IN ('deleted','invalidated')
              AND payload::jsonb->>'call_only' IS DISTINCT FROM 'true') t
        CROSS JOIN LATERAL (VALUES
            ('user', coalesce(p->>'media_type','text'), p->>'text',
             p->>'media_ref', p->>'asr_text', created_at),
            ('assistant', coalesce(p#>>'{model_route,reply_type}','text'), p->>'reply',
             p#>>'{model_route,reply_media_ref}', NULL, coalesce(p->>'finished_at',created_at))
        ) AS m(role,type,content,media_ref,asr_text,created_at)
        WHERE m.content IS NOT NULL AND NOT coalesce((p->'hidden_roles') @> jsonb_build_array(m.role), false)
    """))


def install_history(connection):
    connection.execute(text("""
        CREATE INDEX IF NOT EXISTS ix_turns_topic_time ON records
            ((coalesce(payload::jsonb->>'session_id','legacy')), created_at, id)
            WHERE scope = 'owner' AND kind = 'turn' AND status NOT IN ('deleted','invalidated')
    """))
    install_message_projection(connection)

    # Materialize only the searchable/display fields. A legacy turn write, cancellation,
    # privacy invalidation, or worker update changes the projection in the same transaction.
    for statement in (
        "CREATE TABLE chat_messages AS SELECT * FROM turn_message_projection",
        "ALTER TABLE chat_messages ADD PRIMARY KEY (msg_id)",
        """CREATE FUNCTION history_bigrams(value text) RETURNS text[] LANGUAGE SQL IMMUTABLE
            STRICT PARALLEL SAFE AS $$
            SELECT ARRAY(SELECT DISTINCT ch || following FROM
                (SELECT ch,lead(ch) OVER (ORDER BY n) AS following
                 FROM unnest(string_to_array(lower(value), NULL)) WITH ORDINALITY chars(ch,n)) pairs
                WHERE following IS NOT NULL)
            $$""",
        """CREATE INDEX ix_chat_messages_fulltext ON chat_messages USING gin
            (history_bigrams(content || ' ' || coalesce(asr_text,'')))""",
        "CREATE INDEX ix_chat_messages_turn ON chat_messages(turn_id)",
        "CREATE INDEX ix_chat_messages_page ON chat_messages(session_id,created_at,turn_id,role DESC)",
        "CREATE INDEX ix_chat_messages_media ON chat_messages(type,session_id) WHERE type <> 'text'",
        """CREATE TABLE chat_activity AS SELECT session_id,count(*) AS n,max(created_at) AS latest
            FROM chat_messages GROUP BY session_id""",
        "ALTER TABLE chat_activity ADD PRIMARY KEY (session_id)",
        """CREATE FUNCTION adjust_chat_activity(sid text, delta bigint) RETURNS void LANGUAGE plpgsql AS $$
            BEGIN
                INSERT INTO chat_activity(session_id,n,latest)
                    VALUES (sid,delta,(SELECT max(created_at) FROM chat_messages WHERE session_id=sid))
                    ON CONFLICT (session_id) DO UPDATE
                    SET n=chat_activity.n + excluded.n, latest=excluded.latest;
                DELETE FROM chat_activity WHERE session_id=sid AND n=0;
            END $$""",
        """CREATE FUNCTION sync_chat_messages() RETURNS trigger LANGUAGE plpgsql AS $$
            DECLARE
                old_sid text;
                new_sid text;
                removed bigint := 0;
                added bigint := 0;
            BEGIN
                IF TG_OP <> 'INSERT' AND OLD.kind = 'turn' THEN
                    old_sid := coalesce(OLD.payload::jsonb->>'session_id','legacy');
                    DELETE FROM chat_messages WHERE turn_id = OLD.id;
                    GET DIAGNOSTICS removed = ROW_COUNT;
                END IF;
                IF TG_OP <> 'DELETE' AND NEW.kind = 'turn' THEN
                    new_sid := coalesce(NEW.payload::jsonb->>'session_id','legacy');
                    INSERT INTO chat_messages SELECT * FROM turn_message_projection WHERE turn_id = NEW.id;
                    GET DIAGNOSTICS added = ROW_COUNT;
                END IF;
                IF removed > 0 AND old_sid IS DISTINCT FROM new_sid THEN
                    PERFORM adjust_chat_activity(old_sid,-removed);
                    removed := 0;
                END IF;
                IF added > 0 OR removed > 0 THEN
                    PERFORM adjust_chat_activity(new_sid,added-removed);
                END IF;
                RETURN NULL;
            END $$""",
        """CREATE TRIGGER sync_chat_insert AFTER INSERT ON records FOR EACH ROW
            WHEN (NEW.kind = 'turn') EXECUTE FUNCTION sync_chat_messages()""",
        """CREATE TRIGGER sync_chat_update AFTER UPDATE ON records FOR EACH ROW
            WHEN (OLD.kind = 'turn' OR NEW.kind = 'turn') EXECUTE FUNCTION sync_chat_messages()""",
        """CREATE TRIGGER sync_chat_delete AFTER DELETE ON records FOR EACH ROW
            WHEN (OLD.kind = 'turn') EXECUTE FUNCTION sync_chat_messages()""",
    ):
        connection.execute(text(statement))


TURN_DETAILS = """
    r.status AS turn_status, r.payload::jsonb->>'error' AS turn_error,
    CASE WHEN page.role='assistant' AND r.status='completed'
              AND r.payload::jsonb#>>'{model_route,provider}'='initiative'
              AND r.payload::jsonb#>>'{model_route,trigger}'='home_help'
         THEN (SELECT h.id FROM records h
               WHERE h.id=r.payload::jsonb#>>'{model_route,source_id}'
                 AND h.scope='owner' AND h.kind IN ('home_help','home_request')
                 AND h.status NOT IN ('deleted','invalidated')
                 AND (r.payload::jsonb->'source_ids') ? h.id) END AS help_id,
    CASE WHEN page.role='assistant' AND page.type='text' AND r.status='completed'
              AND (coalesce(r.payload::jsonb->'hidden_roles','[]'::jsonb)='[]'::jsonb
                   OR (r.payload::jsonb->'hidden_roles'='["user"]'::jsonb
                       AND (r.payload::jsonb#>>'{model_route,provider}'='agent_delivery'
                            OR (r.payload::jsonb#>>'{model_route,provider}'='initiative'
                                AND r.payload::jsonb#>>'{model_route,trigger}'='news_brief'))))
         THEN r.payload::jsonb->'dynamic_card' END AS dynamic_card,
    CASE WHEN page.role='assistant' AND page.type='text' AND r.status='completed'
              AND NOT (r.payload::jsonb ? 'dynamic_card')
              AND coalesce(r.payload::jsonb->'hidden_roles','[]'::jsonb)='[]'::jsonb
              AND r.payload::jsonb#>>'{model_route,provider}'='searxng'
              AND r.payload::jsonb#>>'{model_route,decision,state}'='verified'
              AND r.payload::jsonb#>>'{model_route,price_query}'='true'
              AND coalesce(r.payload::jsonb->>'media_type','text')='text'
              AND r.payload::jsonb->>'media_ref' IS NULL
              AND r.payload::jsonb->>'owner_chat'='true'
         THEN r.payload::jsonb->>'text' END AS offer_prompt,
    CASE WHEN page.role='assistant' AND page.type='text' AND r.status='completed'
              AND r.payload::jsonb#>>'{model_route,provider}' IN ('ollama','cloud')
              AND r.payload::jsonb#>>'{dynamic_card,family}'='general'
              AND coalesce(r.payload::jsonb->'hidden_roles','[]'::jsonb)='[]'::jsonb
              AND r.payload::jsonb#>>'{dynamic_card,blocks,0,kind}' IN ('timeline','list')
         THEN true END AS legacy_group,
    CASE WHEN page.role='user' THEN r.payload::jsonb->>'client_request_hash' END AS client_request_hash,
    CASE WHEN page.role='assistant' AND r.status='completed'
              AND r.payload::jsonb#>>'{model_route,provider}'='searxng'
              AND r.payload::jsonb#>>'{model_route,browser_gate}' IN ('login','verification','permission')
         THEN r.payload::jsonb#>>'{model_route,browser_gate}' END AS browser_gate,
    CASE WHEN page.role='assistant' THEN r.payload::jsonb#>>'{model_route,voice_error}' END AS voice_error,
    CASE WHEN page.role='assistant' AND page.type='audio'
              AND r.payload::jsonb#>>'{model_route,reply_voice_seconds}' ~ '^[1-9][0-9]{0,8}$'
         THEN (r.payload::jsonb#>>'{model_route,reply_voice_seconds}')::int END AS voice_seconds,
    r.payload::jsonb->'reminder'->>'state' AS reminder_state,
    CASE WHEN page.role='assistant' AND r.payload::jsonb#>>'{reminder,subtype}'='approval'
              AND r.payload::jsonb#>>'{reminder,state}'='proposed'
              AND coalesce(r.payload::jsonb->'hidden_roles', '[]'::jsonb) = '[]'::jsonb
         THEN (
            SELECT jsonb_build_object('state','proposed','subtype','approval','approval_id',a.id,
                                      'title',a.payload::jsonb->>'title')
            FROM records a WHERE a.id=r.payload::jsonb#>>'{reminder,approval_id}'
              AND a.scope='owner' AND a.kind='approval' AND a.status='active'
              AND a.payload::jsonb->>'action'='save_note'
         )
         WHEN page.role='assistant' AND r.payload::jsonb#>>'{reminder,subtype}'='todo'
              AND jsonb_typeof(r.payload::jsonb#>'{reminder,items}')='array'
              AND (coalesce(r.payload::jsonb->'hidden_roles','[]'::jsonb)='[]'::jsonb
                   OR (r.payload::jsonb->'hidden_roles'='["user"]'::jsonb AND
                       (r.payload::jsonb#>>'{model_route,provider}'='reminder_due'
                        OR (r.payload::jsonb#>>'{model_route,provider}'='initiative'
                            AND r.payload::jsonb#>>'{model_route,trigger}'='todo_followup'))))
         THEN (
            SELECT jsonb_build_object('subtype','todo','state',r.payload::jsonb#>>'{reminder,state}',
                       'text',r.payload::jsonb#>>'{reminder,text}',
                       'truncated',r.payload::jsonb#>'{reminder,truncated}',
                       'items',jsonb_agg(entry || jsonb_build_object(
                           'original_revision',entry->'card_revision', 'original_remind_at',entry->'remind_at',
                           'status',c.status, 'card_revision',c.revision,
                           'remind_at',c.payload::jsonb->>'remind_at') ORDER BY ordinal))
            FROM jsonb_array_elements(r.payload::jsonb#>'{reminder,items}') WITH ORDINALITY AS refs(entry,ordinal)
            JOIN records c ON c.id=entry->>'card_id' AND c.kind='card' AND c.scope='owner'
              AND c.payload::jsonb->>'subtype'='todo' AND c.status IN ('active','completed','cancelled')
            HAVING count(*)=jsonb_array_length(r.payload::jsonb#>'{reminder,items}')
         )
         WHEN page.role='assistant' AND r.payload::jsonb#>>'{reminder,card_id}' IS NOT NULL
              AND (coalesce(r.payload::jsonb->'hidden_roles', '[]'::jsonb) = '[]'::jsonb
                   OR (r.payload::jsonb#>>'{model_route,provider}'='reminder_due'
                       AND r.payload::jsonb->'hidden_roles'='["user"]'::jsonb))
         THEN (
            SELECT jsonb_build_object(
                'state', CASE WHEN c.status<>'active' THEN c.status
                              WHEN c.revision>1 THEN 'rescheduled' ELSE 'created' END,
                'card_id', c.id, 'card_revision', c.revision, 'subtype', c.payload::jsonb->>'subtype',
                'title', c.payload::jsonb->>'title', 'remind_at', c.payload::jsonb->>'remind_at',
                'reminded_at', c.payload::jsonb->>'reminded_at', 'completed_at', c.payload::jsonb->>'completed_at',
                'wake_up', c.payload::jsonb->'wake_up',
                'text', c.payload::jsonb->>'text', 'created_at', c.created_at,
                'timezone', c.payload::jsonb->>'timezone', 'repeat_yearly', c.payload::jsonb->'repeat_yearly',
                'next_remind_at', c.payload::jsonb->>'next_remind_at',
                'acknowledged_at', c.payload::jsonb->>'acknowledged_at',
                'acknowledged_turn_id', c.payload::jsonb->>'acknowledged_turn_id')
            FROM records c WHERE c.id = r.payload::jsonb#>>'{reminder,card_id}'
              AND c.scope='owner' AND c.kind='card' AND c.status IN ('active','completed','cancelled')
              AND CASE WHEN c.payload::jsonb->>'due_turn_id' IS NOT NULL
                       THEN c.payload::jsonb->>'due_turn_id'=r.id
                       ELSE r.payload::jsonb#>>'{reminder,state}' <> 'due'
                            AND coalesce(c.payload::jsonb->>'chat_revision', c.revision::text)
                                = coalesce(r.payload::jsonb#>>'{reminder,card_revision}', '1') END
         ) END AS card_reminder,
    CASE WHEN page.role='assistant' AND r.payload::jsonb#>>'{reminder,wake_up}' = 'true'
              AND coalesce(r.payload::jsonb->'hidden_roles', '[]'::jsonb) = '[]'::jsonb
              AND r.payload::jsonb#>>'{reminder,state}' IN ('created','rescheduled')
              AND EXISTS (SELECT 1 FROM records alarm
                          WHERE alarm.id = r.payload::jsonb#>>'{reminder,card_id}'
                            AND alarm.scope='owner' AND alarm.kind='card' AND alarm.status='active'
                            AND alarm.payload::jsonb->>'reminded_at' IS NULL
                            AND coalesce(alarm.payload::jsonb->>'chat_revision', alarm.revision::text)
                                = coalesce(r.payload::jsonb#>>'{reminder,card_revision}', '1')
                            AND alarm.payload::jsonb->>'remind_at' = r.payload::jsonb#>>'{reminder,remind_at}')
         THEN jsonb_build_object('state', r.payload::jsonb#>>'{reminder,state}',
             'card_id', r.payload::jsonb#>>'{reminder,card_id}',
             'title', r.payload::jsonb#>>'{reminder,title}',
             'remind_at', r.payload::jsonb#>>'{reminder,remind_at}', 'wake_up', true)
         END AS wake_reminder,
    CASE WHEN coalesce(r.payload::jsonb->'hidden_roles', '[]'::jsonb) = '[]'::jsonb
         THEN r.payload::jsonb->'reminder'->'options' END AS reminder_options,
    (r.status IN ('failed','interrupted') AND r.payload::jsonb->>'routing'='local_only'
     AND r.payload::jsonb->>'session_id' IS NOT NULL) AS retryable
"""


class TopicTitle(BaseModel):
    title: str = Field(min_length=1, max_length=160)


class NewTopic(TopicTitle):
    session_id: UUID = Field(default_factory=uuid4)
    title: str = Field(default="新话题", min_length=1, max_length=160)


class Favorite(BaseModel):
    favorite: bool


class Transcription(BaseModel):
    asr_text: str = Field(min_length=1, max_length=16000)


def topic_title(value):
    title = value.strip()
    if not title:
        fail(422, "empty_title")
    return title


def message_contains(query):
    # Query parameters are literal substrings, including percent and underscore.
    contains = "strpos(lower(content),lower(:q)) > 0 OR strpos(lower(coalesce(asr_text,'')),lower(:q)) > 0"
    if len(query) >= 2:
        contains = f"""history_bigrams(content || ' ' || coalesce(asr_text,'')) @> history_bigrams(:q)
            AND ({contains})"""
    return contains


def index_sessions(db, query="", media=None, since=None, until=None, offset=0, limit=30, topic=None):
    contains = message_contains(query)
    options = {"q": query, "offset": offset, "limit": limit}
    conditions = []
    for key, sql, value in [
        ("media", "EXISTS (SELECT FROM chat_messages m WHERE m.session_id=t.id AND m.type=:media)", media),
        ("since", "updated_at >= :since", since),
        ("until", "updated_at < :until", until),
        ("topic", "id=:topic", topic),
    ]:
        if value is not None:
            conditions.append(sql)
            options[key] = value
    if query:
        conditions.append("""(strpos(lower(title),lower(:q)) > 0 OR EXISTS
            (SELECT FROM matches m WHERE m.session_id=t.id))""")
    where = " AND ".join(conditions) or "true"
    statement = f"""
        WITH matches AS MATERIALIZED (
            SELECT DISTINCT ON (session_id) session_id,msg_id,
                CASE WHEN strpos(lower(content),lower(:q))>0 THEN content ELSE asr_text END AS excerpt
            FROM chat_messages WHERE :q<>'' AND ({contains})
            ORDER BY session_id,created_at,turn_id,role DESC
        ), topics AS (
            SELECT r.id, r.payload::jsonb->>'title' AS title,
                coalesce(a.n,0) AS message_count, coalesce(a.latest,r.created_at) AS updated_at
            FROM records r LEFT JOIN chat_activity a ON a.session_id=r.id
            WHERE r.scope='owner' AND r.kind='chat_session' AND r.status='active'
            UNION ALL
            SELECT 'legacy','历史对话',n,latest FROM chat_activity WHERE session_id='legacy'
                AND NOT EXISTS (SELECT FROM records WHERE id='legacy')
        ), page AS (
            SELECT * FROM topics t WHERE {where}
            ORDER BY updated_at DESC,id DESC OFFSET :offset LIMIT :limit
        )
        SELECT p.id AS session_id,p.title,p.message_count,p.updated_at,
          coalesce((SELECT left(content,160) FROM chat_messages WHERE session_id=p.id
                ORDER BY created_at DESC,turn_id DESC,role ASC LIMIT 1),'') AS summary,
          ARRAY(SELECT media_ref FROM chat_messages WHERE session_id=p.id AND type='image'
                AND media_ref IS NOT NULL ORDER BY created_at DESC LIMIT 3) AS thumbnails,
          hit.msg_id AS match_id, hit.excerpt AS match_excerpt
        FROM page p LEFT JOIN matches hit ON hit.session_id=p.id ORDER BY p.updated_at DESC,p.id DESC
    """
    with db.sessions() as session:
        return [dict(row) for row in session.execute(text(statement), options).mappings()]


def utc(value):
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def session_routes(service):
    router = APIRouter(prefix="/sessions")
    db = service.db

    def summary(sid):
        rows = index_sessions(db, topic=sid)
        if not rows:
            fail(410, "session_deleted")
        return rows[0]

    @router.post("")
    def create(body: NewTopic):
        sid = str(body.session_id)
        with db.tx() as s:
            row = s.get(Record, sid)
            if not row:
                row = db.add(s, "owner", "chat_session", {"title": topic_title(body.title)})
                row.id = sid
            elif row.kind != "chat_session" or row.scope != "owner" or row.status != "active":
                fail(409, "session_id_unavailable")
        return summary(sid)

    @router.get("")
    def sessions(q: str = Query("", max_length=500), media: Literal["image","audio","video","file"] | None = None,
                 since: datetime | None = None, until: datetime | None = None,
                 offset: int = Query(0, ge=0), limit: int = Query(30, ge=1, le=100)):
        return index_sessions(db, q.strip(), media, utc(since), utc(until), offset, limit)

    @router.patch("/{sid}")
    def rename(sid: str, body: TopicTitle):
        title = topic_title(body.title)
        with db.tx() as s:
            service.active_topic(s, sid)
            row = s.get(Record, sid)
            if not row:
                row = db.add(s, "owner", "chat_session", {"title": title})
                row.id = sid
            else:
                row.payload = json.dumps({"title": title})
                row.revision += 1
        return summary(sid)

    @router.delete("/{sid}")
    def delete_session(sid: str):
        with db.tx() as s:
            row = s.get(Record, sid)
            if sid == "legacy" and not row:
                if not s.execute(text("SELECT 1 FROM chat_activity WHERE session_id='legacy'")).scalar():
                    fail(404, "record_not_found")
                row = db.add(s, "owner", "chat_session", {"title": "历史对话"})
                row.id = sid
            elif not row or row.scope != "owner" or row.kind != "chat_session":
                fail(404, "record_not_found")
            if row.status != "deleted":
                row.status = "deleted"
                row.revision += 1
                from . import home_clips
                from .initiative import revoke_topic
                revoke_topic(db, s, sid)
                home_clips.revoke_topic(s, sid)
                db.emit(s, "owner", "session.deleted", {"session_id": sid})
        return {"session_id": sid}

    @router.get("/{sid}/messages")
    def messages(sid: str, offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100),
                 around: str | None = Query(None, max_length=96), latest: bool = False,
                 q: str = Query("", max_length=500)):
        with db.sessions() as s:
            service.active_topic(s, sid)
            order = "created_at,turn_id,role DESC"
            start = ":offset"
            if around:
                start = """(SELECT greatest(0, (SELECT count(*) FROM chat_messages m
                    WHERE m.session_id=:sid AND ((m.created_at,m.turn_id)<(hit.created_at,hit.turn_id)
                      OR (m.created_at=hit.created_at AND m.turn_id=hit.turn_id AND m.role>hit.role))) - 10)
                    FROM chat_messages hit WHERE hit.session_id=:sid AND hit.msg_id=:around)"""
            query = f"""
                WITH start AS (SELECT CAST({start} AS bigint) AS n),
                page AS (
                    SELECT * FROM chat_messages WHERE session_id=:sid
                        AND (SELECT n FROM start) IS NOT NULL ORDER BY {order}
                    OFFSET (SELECT n FROM start) LIMIT :limit
                )
                SELECT page.*, (SELECT n FROM start) + row_number() OVER (ORDER BY {order})-1 AS position
                FROM page ORDER BY {order}
            """
            if latest and not around:
                query = f"""
                    WITH page AS (
                        SELECT * FROM chat_messages WHERE session_id=:sid
                        ORDER BY created_at DESC,turn_id DESC,role LIMIT :limit
                    )
                    SELECT page.*,(SELECT n FROM chat_activity WHERE session_id=:sid)
                        - count(*) OVER () + row_number() OVER (ORDER BY {order})-1 AS position
                    FROM page ORDER BY {order}
                """
            if q.strip():
                query = f"""
                    WITH ordered AS (
                        SELECT *,row_number() OVER (ORDER BY {order})-1 AS position
                        FROM chat_messages WHERE session_id=:sid
                    )
                    SELECT * FROM ordered WHERE position>=:offset AND
                        (strpos(lower(content),lower(:q))>0 OR strpos(lower(coalesce(asr_text,'')),lower(:q))>0)
                    ORDER BY position LIMIT :limit
                """
            query = f"""
                SELECT page.*, {TURN_DETAILS}
                FROM ({query}) page JOIN records r ON r.id=page.turn_id
                ORDER BY page.position
            """
            return [_message(row, s) for row in s.execute(text(query), {
                "sid":sid, "limit":limit, "offset":offset, "around":around, "q":q.strip(),
            }).mappings()]

    @router.get("/{sid}/export")
    def export(sid: str):
        with db.sessions() as s:
            service.active_topic(s, sid)
            record = s.get(Record, sid)
            title = json.loads(record.payload)["title"] if record else "历史对话"

        def archive():
            yield title
            with db.sessions() as session:
                query = text("""
                    SELECT role,created_at,content,media_ref,asr_text FROM chat_messages
                    WHERE session_id=:sid ORDER BY created_at,turn_id,role DESC
                """).execution_options(yield_per=128)
                rows = session.execute(query, {"sid":sid}).mappings()
                for batch in rows.partitions(128):
                    lines = []
                    for message in batch:
                        role = "我" if message["role"] == "user" else "Fairy"
                        lines.append(f"\n\n{message['created_at']}  {role}\n{message['content']}")
                        if message["asr_text"] and message["asr_text"] != message["content"]:
                            lines.append("\n转写　" + message["asr_text"])
                        if message["media_ref"]:
                            lines.append("\n附件　" + message["media_ref"])
                    yield "".join(lines)

        return StreamingResponse(archive(), media_type="text/plain; charset=utf-8",
                                 headers={"Cache-Control":"private, no-store"})

    def edit(sid, mid, action, value):
        with db.tx() as s:
            service.active_topic(s, sid)
            message = s.execute(text("""
                SELECT turn_id,role,type FROM chat_messages WHERE session_id=:sid AND msg_id=:mid
            """), {"sid":sid, "mid":mid}).mappings().first()
            if not message:
                fail(404,"message_not_found")
            row = service.get(s, message["turn_id"], "turn")
            data = json.loads(row.payload)
            if action == "asr_text":
                if message["type"] != "audio" or message["role"] != "user":
                    fail(422,"audio_message_required")
                data[action] = value
            else:
                roles = set(data.get(action, []))
                if value:
                    roles.add(message["role"])
                else:
                    roles.discard(message["role"])
                data[action] = sorted(roles)
            row.payload = json.dumps(data)
            row.revision += 1
            if action in ("hidden_roles", "asr_text"):
                from .initiative import revoke_derived
                revoke_derived(db, s, [row.id])
            if action == "hidden_roles":
                if message["role"] == "user":
                    from .home_clips import revoke_turn

                    revoke_turn(s, row.id)
                db.emit(s, "owner", "message.deleted", {"session_id":sid, "msg_id":mid, "at": now()})
        return {"msg_id":mid, "favorite":value} if action == "favorite_roles" else {"msg_id":mid}

    @router.patch("/{sid}/messages/{mid}")
    def favorite(sid: str, mid: str, body: Favorite):
        return edit(sid, mid, "favorite_roles", body.favorite)

    @router.delete("/{sid}/messages/{mid}")
    def delete(sid: str, mid: str):
        return edit(sid, mid, "hidden_roles", True)

    @router.post("/{sid}/messages/{mid}/asr")
    def transcription(sid: str, mid: str, body: Transcription):
        return edit(sid, mid, "asr_text", body.asr_text)

    return router


class ConversationMessage(BaseModel):
    msg_id: str
    turn_id: str
    help_id: str | None = Field(None, description="Linked owner request. Fetch current actions from the help inbox.")
    client_request_hash: str | None = Field(None, description="SHA-256 of the original request key on owner messages.")
    session_id: str
    role: Literal["assistant", "user"]
    type: str
    content: str
    media_ref: str | None
    asr_text: str | None
    created_at: str
    favorite: bool
    turn_status: str
    turn_error: str | None
    browser_gate: Literal["login", "verification", "permission"] | None = None
    voice_error: str | None
    voice_seconds: int | None = Field(None, ge=1)
    reminder_state: str | None
    card_reminder: dict | None = None
    dynamic_card: dict | None = None
    wake_reminder: dict | None
    reminder_options: list[str] | None
    retryable: bool | None
    position: int = Field(description="Zero-based chronological position within this page.")


class ConversationPage(BaseModel):
    messages: list[ConversationMessage]
    next_before: str | None


class ConversationContext(ConversationPage):
    next_after: str | None


class SessionSummary(BaseModel):
    session_id: str
    title: str
    summary: str
    message_count: int
    updated_at: str
    thumbnails: list[str]
    match_id: str | None
    match_excerpt: str | None


def decode_before(value):
    try:
        raw = b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
        created_at, turn_id, role = raw.decode("utf-8").split("\0")
        if not created_at or not turn_id or role not in ("user", "assistant"):
            raise ValueError
    except ValueError:
        fail(422, "invalid_history_cursor")
    return {"at": created_at, "turn": turn_id, "assistant": role == "assistant"}


def encode_cursor(row):
    key = "\0".join(row[field] for field in ("created_at", "turn_id", "role"))
    return urlsafe_b64encode(key.encode()).decode().rstrip("=")


def message_boundary(row):
    return {"at": row["created_at"], "turn": row["turn_id"], "assistant": row["role"] == "assistant"}


def _message(row, session):
    from .dynamic_cards import _PLAIN, offer_layout, legacy_comparison, projected_style

    result = dict(row)
    if result.pop("legacy_group", None):
        if projected := legacy_comparison(result["content"], result["created_at"]):
            result["dynamic_card"] = projected_style(session, projected)
    prompt = result.pop("offer_prompt", None)
    if prompt and not _PLAIN.search(prompt) and (card := offer_layout(result["content"])):
        result["dynamic_card"] = projected_style(session, card)
    elif (saved := result.get("dynamic_card")) and saved.get("family") in ("comparison", "offers", "catalog") and "feedback" not in saved.get("actions", []):
        result["dynamic_card"] = projected_style(session, saved)
    return result


def timeline_rows(session, limit, *, descending=True, boundary=None, filters=(), params=None):
    conditions = ["""coalesce((SELECT topic.scope='owner' AND topic.kind='chat_session'
                           AND topic.status='active' FROM records topic WHERE topic.id=m.session_id),
                           m.session_id='legacy')""", *filters]
    options = {**(params or {}), "limit": limit}
    direction = "DESC" if descending else "ASC"
    if boundary:
        operator = "<" if descending else ">"
        conditions.append(f"(m.created_at,m.turn_id,(m.role='assistant')) {operator} (:at,:turn,:assistant)")
        options.update(boundary)
    order = f"created_at {direction},turn_id {direction},(role='assistant') {direction}"
    query = f"""
        WITH page AS (
            SELECT m.* FROM chat_messages m WHERE {" AND ".join(conditions)}
            ORDER BY {order} LIMIT :limit
        )
        SELECT page.*, {TURN_DETAILS}
        FROM page JOIN records r ON r.id=page.turn_id
        ORDER BY page.created_at {direction},page.turn_id {direction},(page.role='assistant') {direction}
    """
    return [_message(row, session) for row in session.execute(text(query), options).mappings()]


def numbered(rows):
    for position, row in enumerate(rows):
        row["position"] = position
    return rows


def older_page(session, limit, before, *, newest_first=False, filters=(), params=None):
    rows = timeline_rows(session, limit + 1, boundary=decode_before(before) if before else None,
                         filters=filters, params=params)
    page = rows[:limit]
    next_before = encode_cursor(page[-1]) if len(rows) > limit else None
    page.reverse()
    numbered(page)
    if newest_first:
        page.reverse()
    return {"messages": page, "next_before": next_before}


def accepts_history_gzip(headers):
    # A specific coding takes precedence over the wildcard, including gzip;q=0.
    qualities = {}
    for header in headers.getlist("accept-encoding"):
        for item in header.lower().split(","):
            coding, _, parameter = item.strip().partition(";")
            if parameter:
                name, _, value = parameter.strip().partition("=")
                try:
                    quality = float(value) if name.strip() == "q" else 0
                except ValueError:
                    quality = 0
            else:
                quality = 1
            qualities[coding.strip()] = quality
    gzip_quality = qualities.get("gzip", qualities.get("*", 0))
    return 0 < gzip_quality <= 1 and gzip_quality >= qualities.get("identity", 0)


class HistoryJSONRoute(APIRoute):
    def get_route_handler(self):
        handle = super().get_route_handler()

        async def history_response(request: Request):
            response = await handle(request)
            if len(response.body) >= 500:
                response.headers.add_vary_header("Accept-Encoding")
                if accepts_history_gzip(request.headers):
                    response.body = await run_in_threadpool(gzip.compress, response.body, compresslevel=4, mtime=0)
                    response.headers["Content-Encoding"] = "gzip"
                    response.headers["Content-Length"] = str(len(response.body))
            return response

        return history_response


def conversation_routes(service, require_owner):
    router = APIRouter(dependencies=[Depends(require_owner)])
    history = APIRouter(route_class=HistoryJSONRoute)
    db = service.db

    @router.get("/sessions/{sid}", response_model=SessionSummary)
    def session_summary(sid: str):
        rows = index_sessions(db, topic=sid)
        if rows:
            return rows[0]
        with db.sessions() as session:
            service.active_topic(session, sid)
        fail(404, "record_not_found")

    @history.get("/conversation/messages", response_model=ConversationPage)
    def conversation_messages(request: Request, response: Response, limit: int = Query(40, ge=1, le=100),
                              before: str | None = Query(None, min_length=1, max_length=2048)):
        """Return the latest visible owner messages in chronological order, or the page before a cursor."""
        response.headers["Cache-Control"] = "private, no-store"
        response.headers.add_vary_header("X-Fairy-Request-Echo")
        # Older mobile clients draw the in-flight draft locally but cannot
        # match a streamed echo until the final reply supplies the turn ID.
        filters = ()
        if request.headers.get("X-Fairy-Request-Echo") != "sha256":
            filters = ("""NOT EXISTS (SELECT FROM records t WHERE t.id=m.turn_id
                          AND t.status='pending' AND t.payload::jsonb->>'streamed'='true')""",)
        with db.sessions() as session:
            return older_page(session, limit, before, filters=filters)

    @history.get("/conversation/search", response_model=ConversationPage)
    def search_messages(q: str = Query("", max_length=500),
                        category: Literal["all", "text", "image", "video", "audio", "file", "link", "favorite"] = "all",
                        since: datetime | None = None, until: datetime | None = None,
                        before: str | None = Query(None, min_length=1, max_length=2048),
                        limit: int = Query(40, ge=1, le=100)):
        """Return visible matching messages newest first. Since is inclusive and until is exclusive."""
        filters, params = [], {}
        if q.strip():
            params["q"] = q.strip()
            filters.append(f"({message_contains(params['q'])})")
        if category == "favorite":
            filters.append("m.favorite")
        elif category == "link":
            filters.append("m.content ~* 'https?://[^[:space:]]+'")
        elif category != "all":
            filters.append("m.type=:category")
            params["category"] = category
        for name, op, bound in (("since", ">=", since), ("until", "<", until)):
            if bound is not None:
                params[name] = utc(bound)
                filters.append(f"m.created_at {op} :{name}")
        with db.sessions() as session:
            return older_page(session, limit, before, newest_first=True, filters=filters, params=params)

    @history.get("/conversation/context", response_model=ConversationContext)
    def message_context(message_id: str | None = Query(None, min_length=1, max_length=96),
                        before: str | None = Query(None, min_length=1, max_length=2048),
                        after: str | None = Query(None, min_length=1, max_length=2048),
                        limit: int = Query(40, ge=1, le=100)):
        """Return chronological context. Supply exactly one anchor message ID, older cursor, or newer cursor."""
        if sum(value is not None for value in (message_id, before, after)) != 1:
            fail(422, "one_history_anchor_required")
        with db.sessions() as session:
            # Resolve the anchor and both edges against a single visibility snapshot.
            session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            if message_id:
                hit = timeline_rows(session, 1, filters=["m.msg_id=:mid"], params={"mid": message_id})
                if not hit:
                    fail(404, "message_not_found")
                boundary = message_boundary(hit[0])
                older = timeline_rows(session, limit, boundary=boundary)
                newer = timeline_rows(session, limit, descending=False, boundary=boundary)
                # Balance around the hit, filling unused places from the other side at the ends.
                n_older = min(len(older), max(limit // 2, limit - 1 - len(newer)))
                n_newer = min(len(newer), limit - 1 - n_older)
                page = older[:n_older][::-1] + hit + newer[:n_newer]
                has_older, has_newer = len(older) > n_older, len(newer) > n_newer
            else:
                boundary = decode_before(before or after)
                rows = timeline_rows(session, limit + 1, descending=bool(before), boundary=boundary)
                page = rows[:limit]
                if before:
                    page.reverse()
                    has_older = len(rows) > limit
                    has_newer = bool(page and timeline_rows(session, 1, descending=False,
                                                            boundary=message_boundary(page[-1])))
                else:
                    has_older = bool(page and timeline_rows(session, 1, boundary=message_boundary(page[0])))
                    has_newer = len(rows) > limit
        return {"messages": numbered(page), "next_before": encode_cursor(page[0]) if has_older else None,
                "next_after": encode_cursor(page[-1]) if has_newer else None}

    router.include_router(history)
    return router
