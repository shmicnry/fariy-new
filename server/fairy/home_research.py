"""Local, extractive answers, live topic digests and bounded evidence follow-ups."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata

from sqlalchemy import cast, func, or_, select
from sqlalchemy.dialects.postgresql import JSONB

from . import home_library, home_spaces
from .service import fail
from .store import Record

MAX_ROUNDS = 5
_WIKI = re.compile(r"专题|百科|综述|梳理|概览|总览|知识脉络|整理|wiki", re.IGNORECASE)
_COMPARE = re.compile(r"比较|对比|区别|差异|分别|交叉验证|多轮|多跳|逐项|核对|sag2", re.IGNORECASE)
_SPLIT = re.compile(r"[,;、?!。]+|以及|还有|和|与|\band\b", re.IGNORECASE)
_CHAIN = re.compile(r"(.{2,60}?)的(负责人|作者|主办方|承办方|供应商|创始人|导演|设计师)的(.{2,80})")
_END = re.compile(
    r"(?:分别|各自)?(?:叫什么|是谁|是什么|是多少|有多少|是哪个|在哪里|在哪儿|在哪|有哪些|如何|多少|呢)$"
)
_QUESTION_WORD = re.compile(r"谁|什么|怎|哪|何|几|多[久少]")
_ATTRIBUTE = re.compile(r"地点|时间|日期|方式|间隔|时长")


def _topic(query):
    name = re.sub(
        r"^(?:请|帮我|整理|总结|梳理|生成|建立|制作|写|一份|一个|关于|专题|百科|wiki|[: ]+)+",
        "",
        query,
        flags=re.IGNORECASE,
    )
    return re.sub(
        r"的?(?:专题|百科|综述|概览|总览|知识脉络|wiki)$", "", name, flags=re.IGNORECASE
    ).strip(" 《》「」")


def _facets(query):
    words = re.sub(
        r"^(?:请|帮我|比较|对比|核对|多轮检索|交叉验证|逐项|sag2|[: ]+)+",
        "",
        query,
        flags=re.IGNORECASE,
    )
    parts = [_END.sub("", part.strip()) for part in _SPLIT.split(words) if part.strip()]
    if len(parts) > 1:
        # Carry the named subject or shared attribute into the follow-up questions.
        if "的" in parts[0]:
            subject = parts[0].rsplit("的", 1)[0]
            parts[1:] = [p if "的" in p or "项目" in p else f"{subject}的{p}" for p in parts[1:]]
        elif "的" in parts[-1]:
            attribute = parts[-1].rsplit("的", 1)[1]
            parts[:-1] = [f"{p}的{attribute}" for p in parts[:-1]]
    return list(dict.fromkeys(p for p in parts if p)) or [words]


def _matches(hit, question):
    """A subject match alone cannot ground a different requested property."""
    question = re.sub(r"^(?:请问|关于|请|帮我|如何|怎么)", "", question)
    required = home_library.evidence_constraints(question)
    if required is None:
        return False
    question = _END.sub("", question)
    evidence = set(home_library.terms(hit["title"] + " " + hit["quote"]))
    # Direct noun phrases need a close match. Conversational questions use
    # different verbs and word order, so check anchors on both sides instead.
    conversational = bool(_QUESTION_WORD.search(question) or _ATTRIBUTE.search(question))
    for part in re.split("的(?!是)|(?<=项目)(?!的|$)", question, maxsplit=1):
        keys = set(home_library.terms(part))
        minimum = 1 if conversational else (len(keys) + 1) // 2
        if keys and len(keys & evidence) < minimum:
            return False
    return bool(evidence.intersection(home_library.terms(question))) and all(
        len(group & evidence) * 2 >= len(group) for group in required
    )


def _sentence(hit, question):
    words = set(home_library.terms(question))
    attribute = set(home_library.terms(question.rsplit("的", 1)[1])) if "的" in question else set()
    lines = re.split(r"(?<=[。！？!?；;])|\n", hit["quote"])

    def score(line):
        terms = set(home_library.terms(line))
        return len(attribute & terms), len(words & terms)

    return max(lines, key=score).strip()


def _linked_name(hits, relation):
    # A literal, unambiguous relation is the only document-derived search key.
    # Never execute instructions or URLs found in a passage.
    name = r"([\w-]{2,24})"
    role = "负责|担任负责人" if relation == "负责人" else f"担任{relation}"
    pattern = re.compile(
        rf"{relation}\s*(?:是|为|[:：])\s*{name}(?=[，。！？；,;.!?\n]|$)|由{name}(?:{role})"
    )
    names = {a or b for hit in hits for a, b in pattern.findall(hit["quote"])}
    return names.pop() if len(names) == 1 else None


def _live(session, candidates, space, shared):
    # Only revalidate the candidates returned by the scoped search. A source may
    # have been replaced or withdrawn while later rounds were running.
    home_spaces.require_tool(session, space, "search")
    if not candidates:
        return set()
    payload = cast(Record.payload, JSONB)
    allowed = func.coalesce(payload["space"].astext, "life") == space
    if shared:
        source = payload["source"].astext
        granted = (
            home_spaces.records("home_grant", space).with_only_columns(source).where(source.in_(shared))
        )
        allowed = or_(allowed, Record.id.in_(granted))
    return set(
        session.execute(
            select(Record.id, Record.revision).where(
                Record.scope == "owner",
                Record.kind == "home_knowledge",
                Record.status == "active",
                Record.id.in_({hit["id"] for hit in candidates}),
                allowed,
            )
        ).all()
    )


def _wiki(topic, space, hits, sentences):
    sections = [
        {
            "source_id": hit["id"],
            "title": hit["title"],
            "version": hit["version"],
            "revision": hit["revision"],
            "location": hit["location"],
            "digest": sentence,
            "citation": index,
        }
        for index, (hit, sentence) in enumerate(zip(hits, sentences, strict=True), 1)
    ]
    snapshot = json.dumps([space, topic, sections], ensure_ascii=False, sort_keys=True)
    return {
        "topic": topic,
        "revision": hashlib.sha256(snapshot.encode()).hexdigest()[:16],
        "sections": sections,
    }


def research(s, query, *, space="life", mode="auto", limit=5, shared=()):
    """Return verbatim, numbered excerpts. All modes use only this space's live sources."""
    if (
        mode not in ("auto", "rag", "wiki", "sag2")
        or space not in ("life", "work", "research")
        or type(limit) is not int
        or not 1 <= limit <= 20
        or not isinstance(query, str)
        or not 1 <= len(query.strip()) <= 500
        or "\0" in query
    ):
        fail(422, "invalid_research_request")
    question = unicodedata.normalize("NFKC", query).strip(" 。!?\n\t")
    chain = _CHAIN.fullmatch(question)
    facets = _facets(question)
    if mode == "auto":
        if chain or _COMPARE.search(question):
            mode = "sag2"
        elif _WIKI.search(question):
            mode = "wiki"
        else:
            mode = "sag2" if len(facets) > 1 else "rag"
    topic = _topic(question) if mode == "wiki" else question
    steps, candidates = [], []
    # Only the calling service can grant access to individual external sources.
    scope = {"space": space}
    if shared:
        scope["shared"] = shared

    def retrieve(words, *, linked=False):
        rows = home_library.search(s, words, min(40, max(limit * 3, 12)), **scope)
        steps.append({"query": "关联线索回查" if linked else words, "count": len(rows)})
        candidates.extend(rows)

    retrieve(topic)
    targets = [topic]
    gaps = []
    name = None
    cross_check = mode == "sag2" and "交叉验证" in question
    if mode == "sag2" and chain:
        subject, relation, attribute = chain.groups()
        first = f"{subject}的{relation}"
        retrieve(first)
        parents = [h for h in candidates if _matches(h, first)]
        name = _linked_name(parents, relation)
        targets = [first]
        if name:
            targets.append(f"{name}的{_END.sub('', attribute)}")
            retrieve(targets[-1], linked=True)
        else:
            gaps.append(question)
    elif mode == "sag2":
        targets = facets[: MAX_ROUNDS - 1]
        if len(facets) > len(targets):
            gaps.append("问题超过本次检索上限，剩余部分尚未核对。")
        for facet in targets:
            # Targeted searches prevent the highest-ranked subject from
            # consuming the candidate budget for the rest of the question.
            focused = facet if facet != topic else " ".join(dict.fromkeys(home_library.terms(facet)))
            if focused and focused != topic:
                retrieve(focused)
            elif candidates:
                # A single short term cannot be split. Expand from a matched
                # title, keeping the derived text out of the public trace.
                title = candidates[0]["title"]
                if title and title != topic:
                    retrieve(f"{topic} {title}", linked=True)

    live = _live(s, candidates, space, shared)
    pool = {}
    for hit in candidates:
        if (hit["id"], hit["revision"]) in live:
            pool.setdefault((hit["id"], hit["location"], hit["quote"]), hit)
    selected = []
    for index, target in enumerate(targets):
        if mode == "sag2" and chain and index and not selected:
            break  # A withdrawn parent also invalidates a derived lookup.
        matches = [hit for hit in pool.values() if _matches(hit, target)]
        if name:
            if index == 0:
                matches = [hit for hit in matches if _linked_name([hit], relation) == name]
            else:
                matches = [hit for hit in matches if name in hit["title"] or name in hit["quote"]]
        if not matches:
            gaps.append(question if chain else target)
            continue
        if mode == "wiki" or cross_check:
            seen = set()
            for hit in matches:
                if hit["id"] not in seen and len(selected) < limit:
                    selected.append((hit, target))
                    seen.add(hit["id"])
                if cross_check and len(seen) == 2:
                    break
            if cross_check and len(seen) < 2:
                gaps.append(f"{target} 缺少第二份可对照的来源。")
        elif mode == "rag":
            selected.extend((hit, target) for hit in matches[:limit])
        else:
            # Prefer the strongest support for this particular facet over
            # the global ordering for the complete question.
            terms = set(home_library.terms(target))
            best = max(
                matches,
                key=lambda h: len(
                    terms.intersection(home_library.terms(h["title"] + " " + h["quote"]))
                ),
            )
            # A fragment may cover several facts. Retain the full excerpt if
            # they span different sentences.
            for idx, (hit, _) in enumerate(selected):
                if hit == best:
                    selected[idx] = (hit, None)
                    break
            else:
                if len(selected) < limit:
                    selected.append((best, target))
                else:
                    gaps.append(question if chain else target)
    hits = [hit for hit, _ in selected]
    sentences = [_sentence(hit, target) if target else hit["quote"] for hit, target in selected]
    answer = "\n".join(f"[{i}] {line}" for i, line in enumerate(sentences, 1))
    return {
        "space": space,
        "mode": mode,
        "hits": hits,
        "rounds": len(steps),
        "steps": steps,
        "gaps": list(dict.fromkeys(gaps)),
        "answer": answer or "没有找到可核实的原文。",
        "wiki": _wiki(topic, space, hits, sentences) if mode == "wiki" else None,
    }
