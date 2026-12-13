"""Compare literal, attributed field values without persisting claims or picking a winner."""

import hashlib
import json
import re
import unicodedata
from collections import defaultdict
from datetime import date
from urllib.parse import urlsplit

MAX_QUERY = 120
_BREAK = re.compile(r"[。；;\r\n]")
# Match a whole assertion. Never borrow a subject from a title or another sentence.
_ASSERTION = re.compile(
    r"([\w .&·-]{1,120})的\s*([\w·-]{1,24}?)\s*[:是为]\s*"
    r"([\w .%+:/·-]{1,80})"
)
_DATE = re.compile(r"(\d{4})([-/.])(\d{1,2})\2(\d{1,2})")
_CHINESE_DATE = re.compile(r"(\d{4})年(\d{1,2})月(\d{1,2})日")
_UNCERTAIN = re.compile(
    r"待定|待确认|未定|不详|未知|可能|预计|暂定|尚未|取消|不是|并非|多少|什么|谁|何时|或"
)
_NON_ASSERTION = re.compile(r"是否|不是|并非|不确定|未确定|未确认|待确认|待定|[?？]")
_UNCONFIRMED = re.compile(
    r"未通过|未获批|已否决|作废|已取消|调整为|改为|变更为|更正为|修订为|未披露|未公布|未定|不详|未知|待核实|待议|"
    r"不为|不在|并不|尚未确认|或许|可能|暂定|(?:是多少|是什么|是谁|在哪里|吗)[。！；;!]*$"
)
_LAYOUT_SPACE = re.compile(r"(?<![A-Za-z0-9_]) | (?![A-Za-z0-9_])")
_QUANTITY = re.compile(
    r"[+-]?\d+(?:\.\d+)? ?(?:元|万元|亿元|人|天|小时|分钟|秒|%|公里|米|公斤)"
)


def _normal(text):
    return " ".join(unicodedata.normalize("NFKC", text).split())


def copy_key(text):
    """Ignore layout padding without turning two code tokens into one."""
    return _LAYOUT_SPACE.sub("", _normal(text))


def copy_sha256(text):
    """A layout-tolerant fingerprint for evidence grouping, distinct from file integrity."""
    return hashlib.sha256(copy_key(text).encode()).hexdigest()


def non_assertion(text):
    # Check before parsing 是/为. Otherwise 不是 turns into a field ending in 不.
    return bool(_NON_ASSERTION.search(text.replace(" ", "")))


def unconfirmed(line):
    """Check the whole sentence before a comma can hide a correction or rejection."""
    return non_assertion(line) or bool(_UNCONFIRMED.search(line.strip()))


def clauses(line):
    """Do not split a grouped amount such as 12,000 into two assertions."""
    return re.split(r"(?<!\d)[，,]|[，,](?!\d)", line)


def _value(text):
    # Preserve codes, units and case. Only fold unambiguous, valid calendar dates.
    compact = text.replace(" ", "")
    match = _DATE.fullmatch(compact) or _CHINESE_DATE.fullmatch(compact)
    if match:
        try:
            month, day = match.groups()[-2:]
            return date(int(match[1]), int(month), int(day)).isoformat()
        except ValueError:
            return None
    if ":" in text and not re.fullmatch(
        r"(?:[01]?\d|2[0-3]):[0-5]\d(?::[0-5]\d)?", text
    ):
        return None
    if not any(c.isalnum() for c in text) or _UNCERTAIN.search(text):
        return None
    return compact if _QUANTITY.fullmatch(text) else text


def answer_key(text):
    """Apply the same literal value rules to recall. Free prose keeps its exact case."""
    normalized = _normal(text).strip("。!?")
    return _value(normalized) or normalized


def _claims(query, quote):
    for sentence in _BREAK.split(quote):
        raw = sentence.strip()
        if not raw or len(raw) > 200:
            continue
        statement = _normal(raw)
        if non_assertion(statement):
            continue
        match = _ASSERTION.fullmatch(statement)
        if not match:
            continue
        subject, field, value = (part.strip() for part in match.groups())
        if query not in (
            subject.casefold(),
            f"{subject}的{field}".casefold(),
            f"{subject} {field}".casefold(),
        ):
            continue
        value = _value(value)
        if value:
            yield subject, field, value, raw


def _origins(hits):
    """Merge copies transitively, including a reprint of a second URL spelling."""
    origins = {}
    for hit in hits:
        keys = {("id", hit["id"]), ("body", hit["sha256"])}
        if hit.get("source_key"):
            keys.add(("key", hit["source_key"]))
        if hit.get("url"):
            url = urlsplit(hit["url"])
            keys.add(("url", url.hostname, url.path.rstrip("/")))
        ids = {origins[key] for key in keys if key in origins}
        origin = min(ids | {hit["id"]})
        for key, previous in origins.items():
            if previous in ids:
                origins[key] = origin
        origins.update(dict.fromkeys(keys, origin))
    return {hit["id"]: origins["id", hit["id"]] for hit in hits}


def _compare(query, hits):
    topic = _normal(query).casefold()
    origins = _origins(hits)
    fields = defaultdict(lambda: defaultdict(dict))
    for hit in sorted(hits, key=lambda item: (item["id"], item["location"])):
        for subject, field, value, raw in _claims(topic, hit["quote"]):
            claims = fields[subject, field][origins[hit["id"]]]
            claims.setdefault(
                value,
                {
                    "source_id": hit["id"],
                    "title": hit["title"],
                    "version": hit["version"],
                    "revision": hit["revision"],
                    "location": hit["location"],
                    "quote": raw,
                },
            )

    groups = []
    for (subject, field), documents in sorted(fields.items()):
        values = defaultdict(list)
        for claims in documents.values():
            # Multiple readings within one document are ambiguous, not independent votes.
            if len(claims) == 1:
                value, source = next(iter(claims.items()))
                values[value].append(source)
        if sum(map(len, values.values())) < 2:
            continue
        groups.append(
            {
                "subject": subject,
                "field": field,
                "status": "conflict" if len(values) > 1 else "agreement",
                "values": [{"value": v, "sources": values[v]} for v in sorted(values)],
            }
        )
    return sorted(groups, key=lambda group: group["status"] != "conflict")


def sentence_bounds(body, location, quote):
    """Offsets of intact sentences inside one overlapping, whitespace-trimmed window."""
    position = re.search(r" · 字符 ([0-9]{1,10})$", location)
    if not position or int(position[1]) < 1 or not quote:
        return 0, 0, 0
    start = int(position[1]) - 1
    while start < len(body) and body[start].isspace():
        start += 1
    if not body.startswith(quote, start):
        return 0, 0, 0
    origin = start
    end = start + len(quote)
    while start and body[start - 1] in " \t\u3000":
        start -= 1
    while end < len(body) and body[end] in " \t\u3000":
        end += 1
    left, right = 0, len(quote)
    if start and not _BREAK.match(body[start - 1]):
        first = _BREAK.search(quote)
        if not first:
            return 0, 0, 0
        left = first.end()
        while left < len(quote) and quote[left].isspace():
            left += 1
    if end < len(body) and not _BREAK.match(body[end]):
        last = list(_BREAK.finditer(quote))
        if not last:
            return 0, 0, 0
        right = last[-1].end()
    return left, right, origin + left


def bounded_excerpt(location, quote, bounds):
    """Keep the 1-based Unicode offset in sync with the excerpt highlighted in Web."""
    left, right, offset = bounds
    if left:
        location = location.rsplit(" ", 1)[0] + f" {offset + 1}"
    return location, quote[left:right]


def _verified(source, hits):
    """Check the indexed excerpt against its version and trim cut-off assertions."""
    body = source["text"]
    fingerprint = copy_sha256(body)
    for hit in hits:
        if hit["version"] != source["version"]:
            continue
        bounds = sentence_bounds(body, hit["location"], hit["quote"])
        location, quote = bounded_excerpt(hit["location"], hit["quote"], bounds)
        if quote:
            yield dict(
                hit,
                title=source["title"],
                location=location,
                quote=quote,
                sha256=fingerprint,
                source_key=source["source_key"],
                url=source.get("url"),
            )


def _live_hits(session, space, hits):
    from sqlalchemy import select, text

    from .store import Record

    by_source = defaultdict(list)
    for hit in hits:
        by_source[hit["id"], hit["revision"]].append(hit)
    if not by_source:
        return []
    # Stream only candidate documents. Never retain whole books in the comparison.
    rows = session.execute(
        select(Record.id, Record.revision, Record.payload)
        .where(
            Record.scope == "owner",
            Record.kind == "home_knowledge",
            Record.status == "active",
            Record.id.in_({rid for rid, _ in by_source}),
            text("COALESCE(payload::jsonb->>'space', 'life') = :space").bindparams(
                space=space
            ),
        )
        .execution_options(yield_per=4)
    )
    checked = []
    for rid, revision, payload in rows:
        if candidates := by_source.get((rid, revision)):
            checked.extend(_verified(json.loads(payload), candidates))
    return checked


def compare_routes(home, owner):
    from fastapi import APIRouter, Depends, Request
    from pydantic import BaseModel, ConfigDict, Field

    from . import home_library, home_research, home_spaces
    from .home import check_enabled
    from .home_routes import private
    from .service import fail

    router = APIRouter(
        prefix="/home/compare", dependencies=[Depends(owner), Depends(private)]
    )

    class Comparison(BaseModel):
        model_config = ConfigDict(extra="forbid")
        query: str = Field(min_length=1, max_length=MAX_QUERY)

    # Keep private search terms out of URLs and access logs.
    @router.post("/{space}")
    def compare(space: home_spaces.Space, request: Request, body: Comparison):
        query = body.query
        topic = _normal(query)
        if (
            request.query_params
            or not unicodedata.normalize("NFKC", query).isprintable()
            or len(topic) > MAX_QUERY
            or not any(term.strip("_") for term in home_library.terms(topic))
        ):
            fail(422, "invalid_compare_query")
        with home.db.sessions() as s:
            check_enabled(s)
            hits = home_library.search(s, topic, 60, space=space)
            # Avoid opening books for title-only or partial keyword matches.
            candidates = [
                hit for hit in hits if any(_claims(topic.casefold(), hit["quote"]))
            ]
            checked = _live_hits(s, space, candidates)
            check_enabled(s)
            live = home_research._live(s, checked, space, ())
            verified = [hit for hit in checked if (hit["id"], hit["revision"]) in live]
            return {"space": space, "query": topic, "groups": _compare(topic, verified)}

    return router
