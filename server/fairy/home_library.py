"""Owner-only source versions and located evidence, independent of study courses."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections import Counter
from math import log
from pathlib import Path

from sqlalchemy import delete, select, text

from .document_extract import MAX_TEXT, extract
from .home_spaces import require_tool
from .service import fail
from .store import Record, view


def terms(value):
    words = re.findall(r"[a-z0-9_]+|[\u3400-\u9fff]+", unicodedata.normalize("NFKC", value).casefold())
    for word in words:
        if word.isascii() or len(word) == 1:
            yield word[:80]
        else:
            yield from (word[n : n + 2] for n in range(len(word) - 1))


def passages(content, segments):
    for segment in segments or [{"start": 0, "end": len(content), "label": "text"}]:
        block = content[segment["start"] : segment["end"]]
        # Never silently drop the end of a long section. Offsets are within the source.
        for start in range(0, len(block), 480):
            quote = block[start : start + 512].strip()
            if quote:
                offset = start + segment["start"]
                yield f"{segment['label']} · 字符 {offset + 1}", quote


def extract_source(storage, source):
    suffix = Path(source["path"]).suffix.lower()
    if source["kind"] == "read":
        if suffix not in {".pdf", ".docx", ".md", ".txt"}:
            fail(415, "reader_only_format")
        data = storage.read_source(source["path"])
        try:
            result = extract(data, suffix)
            result["file_sha256"] = hashlib.sha256(data).hexdigest()
            return result
        except (ValueError, UnicodeError):
            fail(422, "book_extract_failed")
    from .media_extract import MAX_MEDIA_BYTES, extract_media

    data = storage.read_source(source["path"], max_bytes=MAX_MEDIA_BYTES)
    info = extract_media(data, suffix, for_library=True)
    if not info.get("text") or not info.get("segments"):
        fail(422, info.get("code", "media_extract_failed"))
    info["file_sha256"] = hashlib.sha256(data).hexdigest()
    return info


def summary(row):
    data = view(row)
    result = {k: data[k] for k in ("id", "title", "version", "sha256", "created_at", "status")}
    return {**result, "space": data.get("space", "life")}


def require_source(s, rid, space):
    row = s.get(Record, rid)
    if (
        not row
        or row.scope != "owner"
        or row.kind != "home_knowledge"
        or json.loads(row.payload).get("space", "life") != space
    ):
        fail(404, "knowledge_not_found")
    if row.status != "active":
        fail(410, "source_revoked")
    return row


def catalog(s, space="life"):
    # Project metadata only. Loading 100 whole books for a status poll can exhaust memory.
    rows = s.execute(
        text("""
        SELECT id, created_at, status, payload::jsonb->>'title' AS title,
               CAST(payload::jsonb->>'version' AS int) AS version,
               payload::jsonb->>'sha256' AS sha256
        FROM records WHERE scope='owner' AND kind='home_knowledge' AND status='active'
          AND COALESCE(payload::jsonb->>'space', 'life') = :space
        ORDER BY created_at DESC, id DESC LIMIT 100
    """),
        {"space": space},
    ).mappings()
    return [dict(r, space=space) for r in rows]


def revoke(s, row):
    if not row or row.scope != "owner" or row.kind != "home_knowledge" or row.status != "active":
        fail(404, "knowledge_not_found")

    # Clear quotations and derived signals in the same transaction as the search index.
    def dependents(kind, source):
        return s.scalars(
            select(Record).where(
                Record.kind == kind,
                Record.scope == "owner",
                text("payload::jsonb->'source_ids' @> CAST(:ref AS jsonb)").bindparams(
                    ref=json.dumps([source])
                ),
            )
        )

    for turn in dependents("turn", row.id):
        data = json.loads(turn.payload)
        if (data.get("model_route") or {}).get("provider") == "home":
            data["reply"] = "本次引用的资料已撤回。"
            turn.payload = json.dumps(data, ensure_ascii=False)
            turn.revision += 1
            for round_record in dependents("round", turn.id):
                item = json.loads(round_record.payload)
                item["reply"] = data["reply"]
                round_record.payload = json.dumps(item, ensure_ascii=False)
                round_record.revision += 1
    for item in dependents("home_activity", row.id):
        data = json.loads(item.payload)
        data["summary"] = "本次阅读的资料已撤回。"
        item.status = "revoked"
        item.payload = json.dumps(data, ensure_ascii=False)
        item.revision += 1
        for rating in dependents("home_interest", item.id):
            rating.status = "withdrawn"
            rating.revision += 1
    for kind in ("home_grant", "home_learning", "home_recipe", "home_recall"):
        for derived in dependents(kind, row.id):
            derived.status = "revoked"
            derived.revision += 1
            derived.payload = json.dumps({"source_ids": [row.id], "space": view(derived)["space"]})
    from .home_wiki import dirty

    retained = json.loads(row.payload)
    dirty(s, retained.get("space", "life"))
    row.payload = json.dumps(
        {key: retained[key] for key in ("source_key", "version", "sha256", "space") if key in retained}
    )
    row.status = "revoked"
    row.revision += 1
    s.execute(
        delete(Record).where(
            Record.kind == "home_passage",
            Record.scope == "owner",
            Record.id.startswith(row.id + ":"),
        )
    )


def put(
    db,
    s,
    title,
    content,
    *,
    source_key="",
    segments=None,
    kind="note",
    restore=False,
    url=None,
    space="life",
):
    """Caller holds owner lock. Only explicit import may restore a revoked source."""
    require_tool(s, space, "import")
    title = title.strip()
    if not title or not content.strip() or "\0" in title + content or len(content) > MAX_TEXT:
        fail(422, "invalid_knowledge")
    identity = source_key or "note:" + unicodedata.normalize("NFKC", title).casefold()
    sha = hashlib.sha256(content.encode()).hexdigest()
    previous = s.scalar(
        select(Record)
        .where(
            Record.kind == "home_knowledge",
            Record.scope == "owner",
        )
        .where(text("COALESCE(payload::jsonb->>'space', 'life') = :space").bindparams(space=space))
        .where(text("payload::jsonb ->> 'source_key' = :source_key").bindparams(source_key=identity))
        .order_by(Record.created_at.desc())
        .limit(1)
    )
    version = 1
    if previous:
        last = view(previous)
        if previous.status == "active":
            if last["sha256"] == sha:
                return summary(previous)
            revoke(s, previous)
        elif not restore:
            fail(409, "source_revoked")
        version = last["version"] + 1
    row = db.add(
        s,
        "owner",
        "home_knowledge",
        {
            "title": title,
            "space": space,
            "source_key": identity,
            "version": version,
            "sha256": sha,
            "text": content,
            "source_type": kind,
            "url": url,
            "locations": segments or [],
        },
    )
    for index, (location, quote) in enumerate(passages(content, segments)):
        keywords = sorted(set(terms(title + " " + quote)))
        piece = db.add(
            s,
            "owner",
            "home_passage",
            {
                "source": row.id,
                "location": location,
                "quote": quote,
                "terms": keywords,
            },
        )
        piece.id = f"{row.id}:{index:06}"
    from .home_wiki import dirty

    dirty(s, space)
    db.emit(s, "owner", "home.indexed", {"id": row.id, "version": version})
    return summary(row)


def evidence_constraints(query):
    """For questions with a named subject or an explicit attribute, require support for both."""
    words = unicodedata.normalize("NFKC", query).strip(" ?!。！？，")
    if re.match(r"^(?:这个|那个|它的|他的|她的|之前提到的|上次提到的|刚才说的)", words):
        return None
    subject = re.match(r"^(?:请问|关于)?([\u3400-\u9fffA-Za-z0-9_-]{2,12}?)项目", words)
    # 'X 的 Y 是什么' cannot be answered by a document that mentions only X.
    attribute = re.search(
        r"的([^的,，、。！!？?]{2,18}?)(?:叫什么|是什么|是多少|有多少|如何|是哪个|在哪儿|在哪里)", words
    )
    required = []
    if subject:
        required.append(set(terms(subject[1])))
    if attribute and not re.search(r"[和与及或]|分别|各自|什么时候|哪一", attribute[1]):
        required.append(set(terms(attribute[1])))
    return required


def search(s, query, limit=5, *, space="life", shared=()):
    """Rank across all active sources, then return only short attributable quotations."""
    require_tool(s, space, "search")
    keys = list(dict.fromkeys(terms(query)))[:48]
    required = evidence_constraints(query)
    if required is None or not keys:
        return []
    rows = (
        s.execute(
            text("""
        SELECT k.id, k.revision, k.payload::jsonb->>'title' AS title,
               k.payload::jsonb->>'version' AS version, p.payload::jsonb AS part
        FROM records p JOIN records k ON k.id=p.payload::jsonb->>'source'
        WHERE p.scope='owner' AND p.kind='home_passage' AND p.status='active'
          AND k.scope='owner' AND k.kind='home_knowledge' AND k.status='active'
          AND (COALESCE(k.payload::jsonb->>'space','life') = :space OR (
              k.id = ANY(CAST(:shared AS text[])) AND EXISTS (
                  SELECT 1 FROM records g WHERE g.kind='home_grant' AND g.scope='owner'
                  AND g.status='active' AND g.payload::jsonb->>'space' = :space
                  AND g.payload::jsonb->>'source' = k.id)))
          AND (p.payload::jsonb->'terms') ?| CAST(:keys AS text[])
        ORDER BY (SELECT count(*) FROM jsonb_array_elements_text(p.payload::jsonb->'terms') t
                  WHERE t.value=ANY(CAST(:keys AS text[]))) DESC, p.id
        LIMIT 60
    """),
            {"keys": keys, "space": space, "shared": list(shared)},
        )
        .mappings()
        .all()
    )
    rows = [
        r
        for r in rows
        if all(
            len(group.intersection(r["part"]["terms"])) >= max(1, (len(group) + 1) // 2)
            for group in required
        )
    ]
    freq = Counter(w for row in rows for w in row["part"]["terms"])

    def score(row):
        part = row["part"]
        counts = Counter(terms(part["quote"]))
        title = set(terms(row["title"]))
        return sum(
            log(1 + (len(rows) + 1) / (freq[k] + 1))
            * (counts[k] / (counts[k] + 0.3 + len(part["quote"]) / 512) + 0.45 * (k in title))
            for k in keys
        )

    results = []
    for r in sorted(rows, key=score, reverse=True):
        part = r["part"]
        results.append(
            {
                "id": r["id"],
                "revision": r["revision"],
                "title": r["title"],
                "version": int(r["version"]),
                "location": part["location"],
                "quote": part["quote"],
            }
        )
        if len(results) == limit:
            break
    return results
