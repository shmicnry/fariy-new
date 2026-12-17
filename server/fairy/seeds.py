"""Read-only projection of repeated, reviewed statements in the current mind view."""
from collections import defaultdict
import hashlib
import json
from urllib.parse import urlsplit

from sqlalchemy import select

from .identity import normalized_fact
from .store import Record


def _url_key(value):
    try:
        parsed = urlsplit(value)
        port = parsed.port
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return None
        port = port or (443 if parsed.scheme == "https" else 80)
        return ("url", parsed.scheme, parsed.hostname, port, parsed.path or "/", parsed.query)
    except (TypeError, ValueError):
        return None


def _root(aliases, key):
    # A changed version at one URL can connect two otherwise separate text copies.
    trail = []
    while key in aliases:
        trail.append(key)
        key = aliases[key]
    for previous in trail:
        aliases[previous] = key
    return key


def source_clusters(session, service, source_ids):
    """Batch current evidence, joining copied text and revisions of the same URL."""
    source_ids = sorted(source_ids)
    sources = {}
    aliases = {}
    for start in range(0, len(source_ids), 500):
        records = session.scalars(select(Record).where(
            Record.id.in_(source_ids[start:start + 500]), Record.scope == "owner",
            Record.kind.in_(("evidence", "material")),
        ))
        for record in records:
            if service.source_eligible(record):
                payload = json.loads(record.payload)
                content = payload.get("text", "")
                origin = ("evidence", record.id)
                if record.kind == "material":
                    origin = ("material", hashlib.sha256(content.encode("utf-8")).hexdigest())
                    address = _url_key(payload.get("url"))
                    if address:
                        url_root = _root(aliases, address)
                        content_root = _root(aliases, origin)
                        if url_root != content_root:
                            aliases[url_root] = content_root
                sources[record.id] = (payload, origin, record.revision)

    return {key: (data, _root(aliases, origin), rev) for key, (data, origin, rev) in sources.items()}


def project_seeds(session, service, memories, suppressed_source_ids, *, visible_source_ids=None, personal=False):
    """Return at most eight leads. IDs reference only current snapshot memories/sources."""
    suppressed = set(suppressed_source_ids)
    visible = None if visible_source_ids is None else set(visible_source_ids)
    groups = defaultdict(list)
    for item in memories:
        subject = item.get("subject")
        quote = item.get("text")
        refs = set(item.get("source_ids") or ())
        if (item.get("kind") != "memory" or item.get("scope") != "owner"
                or item.get("status") != "active" or item.get("reviewed") is not True
                or item.get("category") == "practice_feedback"
                or subject not in ("owner", "assistant") or not quote or not refs
                or item["id"] in suppressed or refs & suppressed
                or (visible is not None and not refs <= visible)):
            continue
        groups[(subject, normalized_fact(quote, subject))].append((item, refs))

    repeated = {key: rows for key, rows in groups.items() if len(rows) >= 2}
    source_ids = {ref for rows in repeated.values() for _, refs in rows for ref in refs}
    sources = source_clusters(session, service, source_ids)
    # Practice feedback and reading material may document an exercise, never a personal habit.
    if personal:
        sources = {key: row for key, row in sources.items() if row[1][0] == "evidence"
                   and row[0].get("speaker") == "owner"
                   and row[0].get("source_type") in {"user_statement", "owner_correction"}}
    seeds = []
    for (subject, statement), rows in repeated.items():
        origins, memory_ids, representative_refs, remaining_refs = set(), [], [], []
        # Prefer narrow evidence bundles. A second review of the same source adds no support.
        for item, refs in sorted(rows, key=lambda pair: (len(pair[1]), pair[0]["id"])):
            if any(ref not in sources or item["text"] not in sources[ref][0].get("text", "") for ref in refs):
                continue
            support = {sources[ref][1] for ref in refs}
            if origins & support:
                continue
            origins.update(support)
            memory_ids.append(item["id"])
            # Include a witness for each sampled memory before additional originals.
            first, *rest = sorted(refs)
            representative_refs.append(first)
            remaining_refs.extend(rest)
        if len(memory_ids) < 2:
            continue
        key = hashlib.sha256((subject + "\x00" + statement).encode("utf-8")).hexdigest()
        seeds.append({
            "id": "seed:" + key, "kind": "tendency_seed", "basis": "repeated_reviewed_statement",
            "subject": subject, "statement": statement, "memory_count": len(memory_ids),
            "source_count": len(origins), "memory_ids": memory_ids[:8],
            "source_ids": (representative_refs + remaining_refs)[:8],
        })
    return sorted(seeds, key=lambda seed: (-seed["source_count"], seed["id"]))[:8]
