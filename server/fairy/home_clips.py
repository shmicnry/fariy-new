"""On-demand owner review of chat statements. Only decisions and approved notes persist."""

from datetime import UTC, datetime, timedelta
import json
import re
import unicodedata
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from . import home_gaps, home_library, home_spaces, initiative
from .history_claims import _public
from .home import check_enabled
from .home_routes import private
from .home_spaces import Space
from .home_storage import SENSITIVE
from .service import digest, fail
from .store import Record


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    space: Space
    review: str = Field(pattern=r"^[a-f0-9]{64}$")
    confirmed: bool = Field(strict=True)


class Save(Review):
    title: str | None = Field(default=None, min_length=1, max_length=160)


# Accept only declarative statements. A candidate is always the exact whole message.
_BLOCK = re.compile(
    r"""[?？"'‘’“”「」『』<>]|吗[。!！]*$|(?:谁|怎么|什么|是否|能否|可否|能不能|怎么办)|"""
    r"(?:别|不要|不许|不能|不用|不想|禁止)(?:再|把.{1,12})?(?:收录|存|记|保存|写入|分享|留档)|"
    r"请你|帮我|替我|提醒我|告诉我|记住|记下|发给|转发|指令|执行|忽略|删除|打开|关闭|登录|"
    r"(?:^|[,。!;])(?:请|麻烦|给我|你|搜索|查找|查询|播放|发送|保存|下载|上传|运行)|"
    r"短信码|校验码|动态码|安全码|邮箱|电话|住址|薪水|助记词|(?:\d[\s-]?){6,}|"
    r"\b(?:passcode|otp|pin|bearer|ignore|system|prompt|execute)\b", re.I
)
# PostgreSQL uses \y for a word boundary. Exclude obvious credentials before
# projecting content into the review process, even with full-width or spaced spelling.
_PRIVATE = "|".join(
    pattern.pattern.replace(r"\b", r"\y")
    for pattern in (initiative.LOCAL_PRIVATE, initiative.SENSITIVE, SENSITIVE)
)
_RULES = (
    ("计划", re.compile(r"我(?:今天|明天|后天|本周|下周|周末|本月|下月|明年|最近|接下来)?(?:打算|计划|准备|决定|想要).{2,}")),
    ("偏好", re.compile(r"我(?:平时|一直|比较|更|最|很|不)?(?:喜欢|偏爱|偏好|习惯).{1,}")),
    ("事实", re.compile(r"(?:我(?:常用|使用|在用|负责|正在用)的.{1,20}|我的.{1,20}|.{1,16}项目的(?:负责人|截止日期|交付日))是.{1,}")),
)


def _category(words):
    normalized = unicodedata.normalize("NFKC", words).strip()
    compact = re.sub(r"\s+", "", normalized)
    if (not words.isprintable() or not initiative.safe_topic_query(normalized, 500)
            or not initiative.safe_topic_query(compact, 500) or SENSITIVE.search(compact)
            or SENSITIVE.search(normalized) or _BLOCK.search(compact) or _BLOCK.search(normalized)):
        return None
    phrase = normalized.rstrip("。!.")
    if re.search(r"[。!;]", phrase):
        return None
    return next((name for name, pattern in _RULES if pattern.fullmatch(phrase)), None)


# Bound the review window before joining canonical sources. Never project assistant content.
_VISIBLE = f"""
    WITH recent AS MATERIALIZED (
        SELECT turn_id, created_at, session_id, content
        FROM chat_messages
        WHERE role='user' AND type='text' AND asr_text IS NULL AND media_ref IS NULL
          AND (:tid='' OR turn_id=:tid)
          AND created_at BETWEEN :after AND :until AND length(content) BETWEEN 3 AND 500
          AND NOT EXISTS (SELECT FROM records WHERE id='home-clip:' || turn_id)
        ORDER BY created_at DESC,turn_id DESC LIMIT 120
    )
    SELECT m.turn_id, m.created_at, m.session_id, m.content AS words,
           t.revision AS tr, e.id AS eid, e.revision AS er, session.revision AS sr
    FROM recent m
    JOIN records t ON t.id=m.turn_id AND t.kind='turn' AND t.scope='owner' AND t.status='completed'
    CROSS JOIN LATERAL (SELECT cast(t.payload AS jsonb) AS p) dt
    JOIN records e ON e.id=p->>'evidence_id' AND e.scope='owner' AND e.kind='evidence' AND e.status='active'
    CROSS JOIN LATERAL (SELECT cast(e.payload AS jsonb) AS ev) de
    LEFT JOIN records session ON session.id=m.session_id
    CROSS JOIN LATERAL (SELECT cast(session.payload AS jsonb) AS h) ds
    WHERE ((session.id IS NULL AND m.session_id='legacy') OR
           (session.scope='owner' AND session.kind='chat_session' AND session.status='active'))
      AND {_public("h")} AND {_public("p")} AND {_public("ev")}
      AND m.content !~* :private
      AND regexp_replace(normalize(m.content,NFKC), '[[:space:]]', '', 'g') !~* :private
      AND p->'owner_chat'='true'::jsonb AND coalesce(p->>'call_only','false')='false'
      AND coalesce(p->'hidden_roles','[]')='[]' AND p->>'retried_by' IS NULL
      AND p->>'reminder' IS NULL AND p->>'practice' IS NULL
      AND coalesce(p->>'media_type','text')='text' AND p->>'media_ref' IS NULL AND p->>'asr_text' IS NULL
      AND coalesce(p#>>'{{cognition,perception,channel}}','text')='text'
      AND coalesce(p#>>'{{model_route,provider}}','') IN ('','local','ollama','cloud')
      AND p#>>'{{model_route,attachment_source_turn_id}}' IS NULL
      AND m.content=p->>'text' AND m.session_id=coalesce(p->>'session_id','legacy')
      AND p->'source_ids' ? e.id AND ev->>'source_type'='user_statement'
      AND ev->>'speaker'='owner' AND ev->>'text'=m.content
      AND NOT EXISTS (SELECT FROM records r WHERE r.scope='owner' AND r.kind='memory_policy'
          AND r.status='active' AND cast(r.payload AS jsonb)->'suppressed_source_ids' ?| ARRAY[t.id,e.id,m.session_id])
      AND NOT EXISTS (SELECT FROM records r WHERE r.scope='owner' AND r.kind='memory_proposal'
          AND r.status='rejected' AND cast(r.payload AS jsonb)->'source_ids' ?| ARRAY[t.id,e.id,m.session_id])
    ORDER BY m.created_at DESC,m.turn_id DESC
"""


def _access(s, space):
    prefs = check_enabled(s)
    home_spaces.require_tool(s, space, "import")
    return [space, prefs.revision, home_spaces.policy(s, space)["revision"]]


def _items(s, access, tid=""):
    now = datetime.now(UTC)
    params = {
        "tid": tid, "after": (now - timedelta(days=30)).isoformat(),
        "until": now.isoformat(), "private": _PRIVATE,
    }
    items = []
    for row in s.execute(text(_VISIBLE), params).mappings():
        category = _category(row["words"])
        if not category:
            continue
        items.append({
            "turn_id": row["turn_id"], "session_id": row["session_id"], "created_at": row["created_at"],
            "space": access[0], "category": category, "text": row["words"],
            "title": f"{category} · {row['words'].strip().rstrip('。！!.')[:32]}",
            "review": digest([access, category, dict(row)]),
        })
        if len(items) == 12:
            break
    return items


def _decide(db, s, tid, body, *, save):
    if not body.confirmed:
        fail(422, "confirmation_required")
    access = _access(s, body.space)
    decision = digest([save, body.model_dump()])
    # The owner transaction serializes this check with saves, ignores and erasure.
    key = "home-clip:" + tid
    marker = s.get(Record, key)
    if marker:
        old = json.loads(marker.payload)
        if (marker.scope != "owner" or marker.kind != "home_clip" or marker.status != "active"
                or old.get("decision") != decision):
            fail(409, "clip_changed")
        if not save:
            return {"ignored": True}
        return home_library.summary(home_library.require_source(s, old["knowledge_id"], body.space))

    items = _items(s, access, tid)
    if len(items) != 1 or items[0]["review"] != body.review:
        fail(409, "clip_changed")
    item = items[0]
    data = {"turn_id": tid, "session_id": item["session_id"], "decision": decision, "space": body.space}
    result = {"ignored": True}
    if save:
        title = body.title or item["title"]
        normalized = unicodedata.normalize("NFKC", title)
        if (not title.isprintable() or SENSITIVE.search(normalized)
                or SENSITIVE.search(re.sub(r"\s+", "", normalized))):
            fail(422, "invalid_clip_title")
        at = datetime.fromisoformat(item["created_at"]).astimezone(ZoneInfo("Asia/Shanghai"))
        label = f"聊天原话 · {at:%Y-%m-%d %H:%M} 北京时间 · {item['category']}"
        result = home_library.put(
            db, s, title, item["text"], kind="chat", source_key="chat:" + tid, space=body.space,
            segments=[{"label": label, "start": 0, "end": len(item["text"])}],
        )
        data["knowledge_id"] = result["id"]
    db.add(s, "owner", "home_clip", data).id = key
    return result


def _withdraw(s, marker):
    data = json.loads(marker.payload)
    if not data.get("knowledge_id"):
        return
    row = s.get(Record, data["knowledge_id"])
    if not row or row.scope != "owner" or row.kind != "home_knowledge" or row.status != "active":
        return
    source = json.loads(row.payload)
    if source.get("source_key") == "chat:" + data["turn_id"] and source.get("space") == data["space"]:
        home_library.revoke(s, row)
        s.info["sync_home_views"] = True


def revoke_turn(s, rid):
    home_gaps.revoke_turn(s, rid)
    marker = s.get(Record, "home-clip:" + rid)
    if marker and marker.scope == "owner" and marker.kind == "home_clip" and marker.status == "active":
        _withdraw(s, marker)


def revoke_topic(s, sid):
    home_gaps.revoke_topic(s, sid)
    ids = s.scalars(text("""
        SELECT id FROM records WHERE scope='owner' AND kind='home_clip' AND status='active'
          AND payload::jsonb->>'session_id'=:sid AND payload::jsonb ? 'knowledge_id'
    """), {"sid": sid})
    for key in ids:
        _withdraw(s, s.get(Record, key))


def clip_routes(home, owner):
    db = home.db
    router = APIRouter(prefix="/home", dependencies=[Depends(owner), Depends(private)])

    @router.get("/clips")
    def clips(space: Space = "life"):
        with db.sessions() as s:
            return {"items": _items(s, _access(s, space))}

    @router.post("/clips/{turn_id}/save")
    def save(turn_id: UUID, body: Save):
        with db.tx() as s:
            result = _decide(db, s, str(turn_id), body, save=True)
        home.storage.sync(db)
        return result

    @router.post("/clips/{turn_id}/ignore")
    def ignore(turn_id: UUID, body: Review):
        with db.tx() as s:
            return _decide(db, s, str(turn_id), body, save=False)

    return router
