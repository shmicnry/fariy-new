"""Owner attestation of authorship for historical statements without a recorded principal."""
from datetime import datetime, timezone
import json
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from .initiative import LOCAL_PRIVATE, SENSITIVE
from .service import fail
from .store import Record, now


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: str = Field(min_length=1, max_length=200)
    cutoff: str = Field(min_length=1, max_length=100)
    turn_ids: list[Annotated[str, Field(min_length=1, max_length=200)]] | None = Field(None, min_length=1, max_length=1000)


class ClaimBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    claim: bool
    selections: list[Selection] = Field(min_length=1, max_length=100)


class ClaimTopic(BaseModel):
    session_id: str
    title: str
    eligible_count: int
    claimed_count: int
    cutoff: str


class ClaimMessage(BaseModel):
    turn_id: str
    text: str
    claimed: bool


class ClaimResult(BaseModel):
    changed: int


def _public(alias):
    # Same eligibility boundaries as initiative._private and Service.source_eligible.
    expiry = f"{alias}#>>'{{quality,expires_at}}'"
    return f"""
        coalesce({alias}->>'visibility','') NOT IN ('private','restricted')
        AND coalesce({alias}->>'private','false') = 'false'
        AND coalesce({alias}->>'sensitive','false') = 'false'
        AND coalesce({alias}->>'principal','owner')='owner'
        AND coalesce({alias}->>'subject_confidence','') NOT IN ('unknown','assumed')
        AND coalesce({alias}#>>'{{quality,rating}}','') NOT IN ('disputed','rejected')
        AND CASE WHEN coalesce({expiry},'')='' THEN true
                 WHEN {expiry} ~ '(Z|[+-][0-9]{{2}}:[0-9]{{2}})$'
                      AND pg_input_is_valid({expiry},'timestamp with time zone')
                 THEN cast({expiry} as timestamptz) > CURRENT_TIMESTAMP ELSE false END
    """


# Aggregate eligibility in PostgreSQL. Preview and mutation use this same relation.
# Bound predicates are applied at the chat_messages index for a single topic.
def _eligible(one_topic):
    return f"""
        WITH eligible AS (
            SELECT m.turn_id, m.session_id, m.content AS text, m.created_at,
                   coalesce(h->>'title','历史对话') AS title, e.id AS eid, e.revision AS er,
                   c.id IS NOT NULL AS claimed, p->>'history_claim' AS previous_id,
                   p->>'history_claim_changed_at' AS changed_at
            FROM chat_messages m
            JOIN records t ON t.id=m.turn_id AND t.kind='turn' AND t.scope='owner' AND t.status='completed'
            CROSS JOIN LATERAL (SELECT cast(t.payload AS jsonb) AS p) dt
            JOIN records e ON e.id=p->>'evidence_id' AND e.scope='owner' AND e.kind='evidence' AND e.status='active'
            CROSS JOIN LATERAL (SELECT cast(e.payload AS jsonb) AS ev) de
            LEFT JOIN records session ON session.id=m.session_id
            CROSS JOIN LATERAL (SELECT cast(session.payload AS jsonb) AS h) ds
            LEFT JOIN records c ON c.id=p->>'history_claim' AND c.scope='owner' AND c.kind='history_claim'
                    AND c.status='active' AND cast(c.payload AS jsonb)->>'confirmed_by'='owner'
                    AND cast(c.payload AS jsonb)->'source_ids'=jsonb_build_array(t.id,e.id)
                    AND cast(c.payload AS jsonb)->>'turn_id'=t.id
                    AND cast(c.payload AS jsonb)->>'evidence_id'=e.id
                    AND cast(c.payload AS jsonb)->'evidence_revision'=to_jsonb(e.revision)
            WHERE m.role='user' AND m.type IN ('text','audio') AND NOT p ? 'owner_chat'
              {"AND m.session_id=:sid" if one_topic else ""}
              AND ((session.id IS NULL AND m.session_id='legacy') OR
                   (session.scope='owner' AND session.kind='chat_session' AND session.status='active'))
              AND {_public('h')} AND {_public('p')} AND {_public('ev')}
              AND length(m.content) BETWEEN 2 AND 500 AND rtrim(m.content) !~ '[?？]$'
              AND m.content !~* :private AND m.content !~* :sensitive
              AND m.content=p->>'text' AND m.session_id=coalesce(p->>'session_id','legacy')
              AND m.type=coalesce(p->>'media_type','text') AND m.asr_text IS NOT DISTINCT FROM (p->>'asr_text')
              AND (m.type='text' OR m.asr_text IS NOT NULL) AND coalesce(m.asr_text, m.content)=m.content
              AND coalesce(p->'hidden_roles','[]')='[]' AND p->>'retried_by' IS NULL
              AND p->>'reminder' IS NULL AND p->>'practice' IS NULL AND (m.type='audio' OR p->>'media_ref' IS NULL)
              AND coalesce(p#>>'{{model_route,provider}}','') IN ('','local','ollama','cloud')
              AND p#>>'{{model_route,attachment_source_turn_id}}' IS NULL
              AND p->'source_ids' ? e.id AND ev->>'source_type'='user_statement' AND ev->>'speaker'='owner'
              AND ev->>'text'=m.content
              AND NOT EXISTS (SELECT 1 FROM records r WHERE r.scope='owner' AND r.kind='memory_policy'
                  AND r.status='active' AND cast(r.payload AS jsonb)->'suppressed_source_ids' ?| ARRAY[t.id,e.id,m.session_id,p->>'history_claim'])
              AND NOT EXISTS (SELECT 1 FROM records r WHERE r.scope='owner' AND r.kind='memory_proposal'
                  AND r.status='rejected' AND cast(r.payload AS jsonb)->'source_ids' ?| ARRAY[t.id,e.id,m.session_id,p->>'history_claim'])
        )
    """


# Changes to evidence create a new selection snapshot. Updating the attestation
# does not change this fingerprint, so an identical request can be safely retried.
_FINGERPRINT = "md5(string_agg(md5(jsonb_build_array(session_id,turn_id,eid,er,text)::text),'' ORDER BY turn_id))"
_PARAMS = {"private": LOCAL_PRIVATE.pattern.replace(r"\b", r"\y"), "sensitive": SENSITIVE.pattern}


def _cutoff(selection):
    try:
        digest, stamp = selection.split("|", 1)
        at = datetime.fromisoformat(stamp)
        if len(digest) != 32 or at.tzinfo is None or at > datetime.now(timezone.utc):
            raise ValueError
        return digest, at
    except ValueError:
        fail(422, "invalid_claim_cutoff")


def _snapshot(session, sid, cutoff):
    digest, stamp = _cutoff(cutoff)
    params = {**_PARAMS, "sid": sid}
    sql = _eligible(True) + " SELECT " + _FINGERPRINT + " FROM eligible"
    if session.execute(text(sql), params).scalar() != digest:
        fail(409, "history_claim_preview_changed")
    return params, stamp


def _apply_topic(session, params, where, claim):
    # Allocate new provenance IDs only for changed rows. Reclaiming after revocation
    # always creates a fresh record, so old answer snapshots cannot become valid again.
    predicate = where + (" AND " if where else " WHERE ") + "claimed <> :claim"
    sql = _eligible(True) + f""",
        changes AS MATERIALIZED (
            SELECT turn_id,eid,er,previous_id,gen_random_uuid()::text AS claim_id
            FROM eligible {predicate}
        ), retired AS (
            UPDATE records r SET status='revoked', revision=r.revision+1
            FROM changes c WHERE r.id=c.previous_id AND r.kind='history_claim'
                AND r.scope='owner' AND r.status='active'
                AND cast(r.payload AS jsonb)->>'turn_id'=c.turn_id
        )"""
    if claim:
        sql += """, inserted AS (
            INSERT INTO records(id,scope,kind,status,revision,created_at,payload)
            SELECT claim_id,'owner','history_claim','active',1,:updated,
                jsonb_build_object('turn_id',turn_id,'evidence_id',eid,'evidence_revision',er,
                                   'confirmed_by','owner','source_ids',jsonb_build_array(turn_id,eid))::text
            FROM changes
        )"""
    edit = ("cast(t.payload AS jsonb) || jsonb_build_object('history_claim',c.claim_id)"
            if claim else "cast(t.payload AS jsonb) - 'history_claim'")
    sql += f""", edited AS (
            UPDATE records t SET revision=t.revision+1,
                payload=(({edit}) || jsonb_build_object('history_claim_changed_at',cast(:updated AS text)))::text
            FROM changes c WHERE t.id=c.turn_id RETURNING t.id
        ) SELECT count(*) FROM edited"""
    return session.execute(text(sql), params).scalar_one()


def history_claim_routes(db, owner):
    router = APIRouter(prefix="/history-claims", dependencies=[Depends(owner)])

    @router.get("/sessions", response_model=list[ClaimTopic])
    def sessions(offset: int = Query(0, ge=0), limit: int = Query(40, ge=1, le=100)):
        stamp = now()
        sql = _eligible(False) + f"""
            SELECT session_id,max(title) AS title,count(*) AS eligible_count,
                   count(*) FILTER (WHERE claimed) AS claimed_count,{_FINGERPRINT} AS digest
            FROM eligible GROUP BY session_id ORDER BY max(created_at) DESC,session_id
            LIMIT :limit OFFSET :offset"""
        with db.sessions() as s:
            rows = s.execute(text(sql), {**_PARAMS,"limit": limit, "offset": offset}).mappings()
            return [ClaimTopic(session_id=r.session_id, title=r.title, eligible_count=r.eligible_count,
                              claimed_count=r.claimed_count, cutoff=r.digest + "|" + stamp) for r in rows]

    @router.get("/sessions/{sid}/messages", response_model=list[ClaimMessage])
    def messages(sid: str, cutoff: str = Query(max_length=100), offset: int = Query(0, ge=0),
                 limit: int = Query(50, ge=1, le=100)):
        with db.sessions() as s:
            s.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            params, _ = _snapshot(s, sid, cutoff)
            sql = _eligible(True) + """ SELECT turn_id,text,claimed FROM eligible
                          ORDER BY created_at DESC,turn_id DESC LIMIT :lim OFFSET :off"""
            return [dict(row) for row in s.execute(text(sql), {**params,"lim": limit, "off": offset}).mappings()]

    @router.post("/apply", response_model=ClaimResult)
    def apply(body: ClaimBatch):
        if len({v.session_id for v in body.selections}) != len(body.selections):
            fail(422, "duplicate_session_selection")
        changed = 0
        with db.tx() as s:
            for selection in body.selections:
                params, stamp = _snapshot(s, selection.session_id, selection.cutoff)
                where = ""
                if selection.turn_ids is not None:
                    params["ids"] = list(set(selection.turn_ids))
                    where = " WHERE turn_id=ANY(CAST(:ids AS text[]))"
                # Validate the entire selection before applying it. The owner transaction
                # serializes simultaneous claims, revocations, forgets and history edits.
                params.update(claim=body.claim, observed=stamp.astimezone(timezone.utc).isoformat(), updated=now())
                sql = _eligible(True) + f"""
                    SELECT count(*) AS count_selected,
                           coalesce(bool_or(claimed <> :claim AND changed_at > :observed), false) AS stale
                    FROM eligible {where}"""
                result = s.execute(text(sql), params).one()
                if result.stale or (where and result.count_selected != len(params["ids"])):
                    fail(409, "history_claim_preview_changed")
                changed += _apply_topic(s, params, where, body.claim)
            if changed:
                db.emit(s, "owner", "history.authorship_changed", {"claim": body.claim, "count": changed})
        return {"changed": changed}

    return router


def current_history_claim(session, turn, claim_id):
    """Recheck consent and original evidence when reading or reusing an old statement."""
    if not turn or not isinstance(claim_id, str):
        return None
    data = json.loads(turn.payload)
    params = {**_PARAMS, "sid": data.get("session_id") or "legacy", "tid": turn.id, "claim_id": claim_id}
    valid = session.scalar(text(_eligible(True) + """
        SELECT true FROM eligible WHERE turn_id=:tid AND claimed AND previous_id=:claim_id
    """), params)
    return session.get(Record, claim_id) if valid else None
