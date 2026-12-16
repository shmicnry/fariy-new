"""Owner-only source versions and located evidence, independent of study courses."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections import Counter
from math import log
from pathlib import Path
from typing import NamedTuple

from sqlalchemy import delete, select, text

from .document_extract import MAX_TEXT, extract
from .home_compare import bounded_excerpt, copy_sha256, non_assertion, sentence_bounds
from .home_spaces import require_tool
from .link_fetch import request_url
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


def limited_media(kind, partial):
    """Even a successful video extraction samples frames, not the entire timeline."""
    return kind == "video" or (kind == "music" and partial is not False)


def coverage_hint(kind, partial):
    if kind not in ("music", "video"):
        return ""
    method = "视频画面抽样与可用语音" if kind == "video" else "语音转写"
    if type(partial) is not bool:
        return method + " · 旧记录识别范围未知"
    return method + (" · 仅部分识别" if partial else "")


def coverage_location(location, kind, partial):
    """Annotate old citations at read time without changing the indexed location."""
    hint = coverage_hint(kind, partial)
    if not hint:
        return location
    for state in (None, True, False):
        prefix = coverage_hint(kind, state) + " · "
        if location.startswith(prefix):
            location = location[len(prefix):]
            break
    return f"{hint} · {location}"


def summary(row):
    data = view(row)
    result = {k: data[k] for k in ("id", "title", "version", "sha256", "created_at", "status")}
    if hint := coverage_hint(data.get("source_type"), data.get("partial")):
        result["coverage"] = hint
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
               payload::jsonb->>'sha256' AS sha256,
               payload::jsonb->>'source_type' AS source_type, payload::jsonb->'partial' AS partial
        FROM records WHERE scope='owner' AND kind='home_knowledge' AND status='active'
          AND COALESCE(payload::jsonb->>'space', 'life') = :space
        ORDER BY created_at DESC, id DESC LIMIT 100
    """),
        {"space": space},
    ).mappings()
    items = []
    for row in rows:
        item = dict(row, space=space)
        if hint := coverage_hint(item.pop("source_type"), item.pop("partial")):
            item["coverage"] = hint
        items.append(item)
    return items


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
        route = data.get("model_route") or {}
        if route.get("provider") == "initiative" and route.get("trigger") == "life_share":
            from .initiative import retire_contact

            retire_contact(s, turn)
        elif route.get("provider") == "home":
            data["reply"] = "本次引用的资料已撤回。"
            data.pop("dynamic_card", None)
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
    # Legacy imports hashed the URL as typed, and collectors sometimes stripped
    # its trailing slash. Preserve the actual request fingerprint before erasure.
    url = retained.get("url")
    if isinstance(url, str) and retained.get("source_key") in (web_key(url), web_key(url.rstrip("/"))):
        try:
            retained["source_key"] = web_key(request_url(url))
        except ValueError:
            pass  # A malformed historical URL must never prevent withdrawal.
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
    from .home_gaps import source_withdrawn

    source_withdrawn(s, retained.get("space", "life"))


def _latest_source(space, source_key):
    # Include tombstones, even for an explicit re-import. Version order survives
    # identical timestamps and clock changes between requests.
    return (
        select(Record)
        .where(
            Record.kind == "home_knowledge",
            Record.scope == "owner",
            text("COALESCE(payload::jsonb->>'space', 'life') = :space").bindparams(space=space),
            text("payload::jsonb->>'source_key' = :key").bindparams(key=source_key),
        )
        .order_by(
            text("CAST(payload::jsonb->>'version' AS integer) DESC"),
            Record.created_at.desc(),
            Record.id.desc(),
        )
        .limit(1)
    )


def source_revision(s, space, source_key):
    """Capture identity and withdrawal state without loading the previous document."""
    return s.execute(
        _latest_source(space, source_key).with_only_columns(
            Record.id, Record.revision, Record.status
        )
    ).one_or_none()


def web_key(url):
    return "web:" + hashlib.sha256(url.encode()).hexdigest()


class ArticleRevision(NamedTuple):
    highest_version: int
    revisions: tuple[tuple[str, int, str], ...]

    @property
    def status(self):
        return self.revisions[0][2] if self.revisions else None


def article_revision(s, space, url):
    """Track all active aliases, including pre-upgrade keys without loading their text."""
    canonical = request_url(url)
    key = web_key(canonical)
    raw = web_key(url)
    rows = s.execute(
        text("""
        SELECT id, revision, status,
               payload::jsonb->>'url' AS url, (payload::jsonb->>'version')::integer AS version
        FROM records
        WHERE scope='owner' AND kind='home_knowledge'
          AND COALESCE(payload::jsonb->>'space','life')=:space
          AND ((status='revoked' AND payload::jsonb->>'source_key' IN (:key, :raw))
               OR (status='active' AND payload::jsonb->>'source_type'='article'
                   AND payload::jsonb->>'source_key' LIKE 'web:%'))
        ORDER BY (status='active') DESC, version DESC, created_at DESC, id DESC
        """),
        {"space": space, "key": key, "raw": raw},
    )
    highest = 0
    revisions = []
    for row in rows:
        if row.status == "active":
            # Collectors may use a coarser key. Only the actual request can
            # establish that two live articles belong to the same version chain.
            try:
                if not row.url or request_url(row.url) != canonical:
                    continue
            except ValueError:
                continue
        highest = max(highest, row.version)
        revisions.append((row.id, row.revision, row.status))
    return ArticleRevision(highest, tuple(revisions))


def withdraw(s, rid, space):
    """Owner withdrawal covers all live spellings of this request in one space."""
    row = require_source(s, rid, space)
    data = json.loads(row.payload)
    url = data.get("url")
    if (data.get("source_type") == "article" and isinstance(url, str)
            and (data.get("source_key") or "").startswith("web:")):
        try:
            aliases = article_revision(s, space, url).revisions
        except ValueError:
            aliases = ()  # An invalid legacy URL must not prevent withdrawal by ID.
        for alias, _, status in aliases:
            if alias != rid and status == "active":
                revoke(s, s.get(Record, alias))
    revoke(s, row)


def put(
    db,
    s,
    title,
    content,
    *,
    source_key="",
    previous_article: ArticleRevision | None = None,
    segments=None,
    kind="note",
    partial=None,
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
    coverage = coverage_hint(kind, partial)
    # The article import route rechecks aliases in this same owner transaction.
    if previous_article is None:
        previous = s.scalar(_latest_source(space, identity))
    else:
        # The first row is the preferred live version (or the latest tombstone).
        # Retire every other live spelling even when the content is unchanged.
        previous = None
        for rid, _, status in previous_article.revisions:
            if previous is None:
                previous = s.get(Record, rid)
            elif status == "active":
                revoke(s, s.get(Record, rid))
    version = 1
    if previous:
        last = view(previous)
        if previous.status == "active":
            # Matching text can move to a different paragraph, page or time range.
            same_evidence = True
            if coverage or kind == "read":
                same_evidence = (segments or []) == (last.get("locations") or [])
            if coverage:
                same_evidence = (same_evidence and kind == last.get("source_type")
                                 and partial == last.get("partial"))
            if last["sha256"] == sha and same_evidence:
                return summary(previous)
            revoke(s, previous)
        elif not restore:
            fail(409, "source_revoked")
        version = (previous_article.highest_version if previous_article else last["version"]) + 1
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
            "copy_sha256": copy_sha256(content),
            "text": content,
            "source_type": kind,
            "url": url,
            "locations": segments or [],
            **({"partial": partial} if coverage else {}),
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
                "location": f"{coverage} · {location}" if coverage else location,
                "quote": quote,
                "terms": keywords,
                "bounds": sentence_bounds(content, location, quote),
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


_ATTRIBUTE_FORMS = (
    ("领取上限", "领用上限", "限领", "最多领取", "最多领用"),
    ("最高温度", "最高温", "峰值温度", "温度峰值"),
    ("最低温度", "最低温", "温度谷值"),
)


def _attribute_variant(query):
    """Expand only an explicit attribute, while retaining subject and modifier."""
    match = re.fullmatch(
        r"(?:请问|关于)?([^，,。！？?的]{2,30}?)(?:现行|当前|目前)?的"
        r"([^，,。！？?的]{2,18}?)(?:是多少|是什么|有多少|为多少)?[？?。]*",
        unicodedata.normalize("NFKC", query).strip(),
    )
    if match:
        for forms in _ATTRIBUTE_FORMS:
            for form in forms:
                if match[2].endswith(form):
                    return match[1], match[2][:-len(form)], forms
    return None


def covers_subject(subject, title, quote):
    """A title may name the parent, but both halves must cover the entire subject."""
    subject, title, quote = (
        unicodedata.normalize("NFKC", value).casefold() for value in (subject, title, quote)
    )
    if subject in title or subject in quote:
        return True
    return any(
        subject[:cut].removesuffix("的") in title and subject[cut:] in quote
        for cut in range(2, len(subject) - 1)
    )


def _supports_variant(variant, title, quote):
    subject, modifier, forms = variant
    for sentence in re.split(r"(?<=[。！？!?；;])|\n", quote):
        if non_assertion(sentence) or re.search(r"未通过|未获批|已否决|已作废", sentence):
            continue
        if not covers_subject(subject, title, sentence):
            continue
        if modifier and modifier not in sentence and modifier not in title:
            continue
        if any(form in sentence for form in forms):
            return True
    return False


def complete_excerpt(s, part):
    """Raw search keeps all words. Claims and exercises require uncut sentences."""
    bounds = part.get("bounds")
    if bounds is None:
        # Pre-existing indexes have no boundaries. Read only the referenced live source.
        row = s.get(Record, part["source"])
        if not row or row.kind != "home_knowledge" or row.scope != "owner" or row.status != "active":
            return part["location"], ""
        bounds = sentence_bounds(view(row)["text"], part["location"], part["quote"])
    return bounded_excerpt(part["location"], part["quote"], bounds)


def search(s, query, limit=5, *, space="life", shared=(), whole_sentences=False, include_passage_id=False):
    """Rank across all active sources, then return only short attributable quotations."""
    require_tool(s, space, "search")
    keys = list(dict.fromkeys(terms(query)))[:48]
    required = evidence_constraints(query)
    if required is None or not keys:
        return []
    variant = _attribute_variant(query)
    if variant:
        keys = list(dict.fromkeys([*keys, *terms(" ".join(variant[2]))]))[:48]
    rows = (
        s.execute(
            text("""
        SELECT k.id, k.revision, p.id AS passage_id, k.payload::jsonb->>'title' AS title,
               k.payload::jsonb->>'source_type' AS source_type, k.payload::jsonb->'partial' AS partial,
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

    def supported(row):
        if variant:
            return _supports_variant(variant, row["title"], row["part"]["quote"])
        return all(
            len(group.intersection(row["part"]["terms"])) >= max(1, (len(group) + 1) // 2)
            for group in required
        )

    rows = [row for row in rows if supported(row)]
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
        location, quote = (complete_excerpt(s, part) if whole_sentences
                           else (part["location"], part["quote"]))
        if not quote:
            continue
        results.append(
            {
                "id": r["id"],
                "revision": r["revision"],
                "title": r["title"],
                "version": int(r["version"]),
                **({"passage_id": r["passage_id"]} if include_passage_id else {}),
                "location": coverage_location(
                    location, r["source_type"], r["partial"]
                ),
                "quote": quote,
            }
        )
        if len(results) == limit:
            break
    return results
