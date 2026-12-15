"""Local, extractive answers, live topic digests and bounded evidence follow-ups."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata

from sqlalchemy import case, cast, func, or_, select, tuple_
from sqlalchemy.dialects.postgresql import JSONB

from . import home_compare, home_library, home_spaces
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
_SUBDIVISION = re.compile(r"[\w·-]{1,12}(?:班|组|队|区|站|厂|部|场|期|季|年|月|层|级|类)")
_CALENDAR = re.compile(
    r"(?:请问|请|关于|帮我)?([\w·-]{2,36}?)(?:在)?(每周|每星期|每月)"
    r"(?:哪一?天|几[日号]?)([\w·-]{2,16})"
)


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
    if variant := home_library._attribute_variant(question):
        return home_library._supports_variant(variant, hit["title"], hit["quote"])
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


def _calendar_lines(hit, question):
    """A recurring time alone is not evidence for the requested event."""
    subject, period, event = question.groups()
    for line in re.split(r"(?<=[。！？!?；;])|\n", hit["quote"]):
        before, _, after = line.partition(period)
        if not after or event not in after or home_compare.non_assertion(line):
            continue
        if not home_library.covers_subject(subject, hit["title"], before):
            continue
        day = re.match(r"[0-9一二三四五六七八九十日天]{1,3}[号日]?", after)
        if day:
            yield line.strip(), day[0], before.strip() or hit["title"]


def _specific_matches(matches, question):
    """Clarify a single requested fact only when live excerpts distinguish its scope."""
    if schedule := _CALENDAR.fullmatch(question):
        supported, dates = [], {}
        for hit in matches:
            for _, day, name in _calendar_lines(hit, schedule):
                dates.setdefault(name, set()).add(day)
                if hit not in supported:
                    supported.append(hit)
        values = {next(iter(days)) for days in dates.values() if len(days) == 1}
        return ([], True) if len(values) > 1 else (supported, False)
    fact = re.fullmatch(
        r"(?:请问|关于|请|帮我)?([\w·-]{2,60})的([\w·-]{2,24}?)"
        r"(?:是多少|有多少|为多少|多少|是什么|是谁|是哪个|在哪里|在哪儿|[是有为]?几(\w{0,3}))",
        question,
    )
    if not fact:
        return matches, False
    subject, field, unit = fact.groups()
    fields = [field]
    if variant := home_library._attribute_variant(question):
        subject, modifier, forms = variant
        fields = [modifier + form for form in forms]
    matches = [
        h for h in matches if home_library.covers_subject(subject, h["title"], h["quote"])
    ]
    # Require the qualifier, literal field and asserted value in the same clause.
    # A shared title by itself does not identify two different objects.
    binding = re.compile(
        rf"([\w·-]{{1,24}}?)(?:的)?(?:{'|'.join(map(re.escape, fields))})\s*"
        r"(?:[:是为]|(?=[0-9零〇一二三四五六七八九十百千万两]))\s*([\w .%+:/·-]{1,40})"
    )
    specific, claims = [], {}
    for hit in matches:
        quote = unicodedata.normalize("NFKC", hit["quote"])
        context = unicodedata.normalize("NFKC", hit["title"]) + " " + quote
        for clause in re.split(r"[,。!;\n]|(?<=\?)", quote):
            claim = binding.fullmatch(clause.strip())
            if not claim or home_compare.non_assertion(clause):
                continue
            label, raw = claim.groups()
            value = home_compare._value(raw)
            if value is None or (unit and not value.endswith(unit)):
                continue
            if label == subject:
                # Other sources may corroborate a direct assertion through the title.
                return matches, False
            if subject.endswith(label) and subject.removesuffix(label).removesuffix("的") in context:
                specific.append(hit)
                break
            if subject in context:
                label = label.removeprefix(subject).removeprefix("的")
                if label:
                    claims.setdefault(label, set()).add(value)
    if specific:
        return specific, False
    # Conflicting accounts about one object still deserve to be shown together.
    values = {next(iter(v)) for v in claims.values() if len(v) == 1}
    return ([], True) if len(values) > 1 else (matches, False)


def _bound(clause, subject, title, field, linked):
    before, _, after = clause.partition(field)
    label = before.strip().removesuffix("的")
    if not home_library.covers_subject(subject, title, label):
        return False
    # A title can supply an omitted subject or scope a qualifier (e.g. two
    # classes under one school). It cannot overrule another named project or
    # substitute a different person in a linked lookup.
    if label and subject not in label and not subject.endswith(label):
        if linked or label.endswith(subject[-2:]):
            return False
        if before.strip().endswith("的") and label not in title and not _SUBDIVISION.fullmatch(label):
            return False
    value = re.sub(r"^(?:是|为|位于|在|[:：])", "", after.strip())
    return any(c.isalnum() for c in value)


def _evidence_lines(hit, question, *, linked=False, cross_check=False):
    """Bind a named property to its owner before ranking excerpts or following a name."""
    lines = re.split(r"(?<=[。！？!?；;])|\n", hit["quote"])
    words = re.sub(r"^(?:请问|关于|请|帮我)", "", question)
    phrase = _END.sub("", words)
    subject, _, field = phrase.rpartition("的")
    if not subject and (compact := re.fullmatch(r"(.{2,12}?项目)(.{2,24})", phrase)):
        subject, field = compact.groups()
    field = re.sub(r"[是有为]?几\w{0,3}$", "", field)
    variant = home_library._attribute_variant(question)
    if variant:
        subject, modifier, forms = variant
        fields = [modifier + form for form in forms]
    else:
        fields = [field]
    # Keep open-ended topic searches and paraphrased requests separate from
    # claims about a named field. A cross-check always needs an assertion.
    if not linked and not cross_check and (not subject or not field or _QUESTION_WORD.search(field)):
        return lines
    title = re.sub(r"[·\s]", "", hit["title"])
    supported = []
    for line in lines:
        if home_compare.unconfirmed(line):
            continue
        # A paraphrase can span a comma, e.g. a condition followed by its
        # consequence. Never use that fallback to override an explicit label.
        if (subject and not linked and not cross_check and not any(f in line for f in fields)
                and home_library.covers_subject(subject, title, line)
                and set(home_library.terms(field)).intersection(home_library.terms(line))
                and _matches({**hit, "quote": line}, question)):
            supported.append(line)
            continue
        # Commas in numbers must not turn 12,000 into a claim about 12.
        for clause in home_compare.clauses(line):
            if not clause.strip():
                continue
            if not subject:
                if home_library.covers_subject(words, title, clause) and _matches(
                    {**hit, "quote": clause}, question
                ):
                    supported.append(clause)
                continue
            if variant and not home_library._supports_variant(variant, hit["title"], clause):
                continue
            literal = next((form for form in fields if form in clause), None)
            if not literal and linked and field == "负责人" and "由" in clause and "负责" in clause:
                literal = "由"
            if literal and _bound(clause, subject, title, literal, linked):
                supported.append(clause)
    return supported


def _sentence(hit, question, *, linked=False, cross_check=False):
    if schedule := _CALENDAR.fullmatch(question):
        for line, _, _ in _calendar_lines(hit, schedule):
            return line
    words = set(home_library.terms(question))
    attribute = set(home_library.terms(question.rsplit("的", 1)[1])) if "的" in question else set()
    lines = _evidence_lines(hit, question, linked=linked, cross_check=cross_check)

    def score(line):
        terms = set(home_library.terms(line))
        return len(attribute & terms), len(words & terms)

    return max(lines, key=score, default="").strip()


def _linked_name(hits, relation, target):
    # A literal, unambiguous relation is the only document-derived search key.
    # Never execute instructions or URLs found in a passage.
    name = r"([\w-]{2,24})"
    role = "负责|担任负责人" if relation == "负责人" else f"担任{relation}"
    pattern = re.compile(
        rf"{relation}\s*(?:是|为|[:：])\s*{name}(?=[，。！？；,;.!?\n]|$)|由{name}(?:{role})"
    )
    names = {a or b for hit in hits for line in _evidence_lines(hit, target, linked=True)
             for a, b in pattern.findall(line)}
    return names.pop() if len(names) == 1 else None


def _sources(candidates, space, shared):
    """Only active revisions found by the scoped retrieval may participate."""
    payload = cast(Record.payload, JSONB)
    allowed = func.coalesce(payload["space"].astext, "life") == space
    if shared:
        source = payload["source"].astext
        granted = (
            home_spaces.records("home_grant", space).with_only_columns(source).where(source.in_(shared))
        )
        allowed = or_(allowed, Record.id.in_(granted))
    return select(Record.id, Record.revision).where(
        Record.scope == "owner",
        Record.kind == "home_knowledge",
        Record.status == "active",
        tuple_(Record.id, Record.revision).in_({(h["id"], h["revision"]) for h in candidates}),
        allowed,
    )


def _live(session, candidates, space, shared):
    # Both permissions and revisions can change during retrieval or fingerprinting.
    home_spaces.require_tool(session, space, "search")
    return set(session.execute(_sources(candidates, space, shared))) if candidates else set()


def _source_keys(session, candidates, space, shared):
    """Keep provenance private. Fetch the body only for older, unindexed fingerprints."""
    home_spaces.require_tool(session, space, "search")
    data = cast(Record.payload, JSONB)
    fingerprint = data["copy_sha256"].astext
    query = _sources(candidates, space, shared).add_columns(
        data["source_key"].astext,
        data["url"].astext,
        func.coalesce(data["space"].astext, "life"),
        fingerprint,
        case((fingerprint.is_(None), data["text"].astext)),
    )
    keys = {}
    for rid, revision, key, url, origin_space, digest, body in session.execute(
        query.execution_options(yield_per=4)
    ):
        # Default note keys are title-based and unique only within the source space.
        if key and key.startswith("note:"):
            key = (origin_space, key)
        keys[rid, revision] = {
            "id": rid,
            "source_key": key,
            "url": url,
            "sha256": digest or home_compare.copy_sha256(body),
        }
    return keys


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


def research(s, query, *, space="life", mode="auto", limit=5, shared=(), distinct_sources=False):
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
    steps, candidates, rounds = [], [], []
    cross_check = mode == "sag2" and "交叉验证" in question
    distinct = mode == "wiki" or cross_check or (distinct_sources and mode == "rag")
    # Only the calling service can grant access to individual external sources.
    scope = {"space": space}
    if shared:
        scope["shared"] = shared

    def retrieve(words, *, linked=False):
        # Use the library's bounded candidate pool before applying the display
        # limit. A run of reprints must not hide a lower-ranked second origin.
        size = 60 if distinct else min(40, max(limit * 3, 12))
        rows = home_library.search(s, words, size, whole_sentences=True, **scope)
        steps.append({"query": "关联线索回查" if linked else words, "count": len(rows)})
        candidates.extend(rows)
        rounds.append(rows)

    retrieve(topic)
    targets = [topic]
    gaps = []
    name = None
    if mode == "sag2" and chain:
        subject, relation, attribute = chain.groups()
        first = f"{subject}的{relation}"
        retrieve(first)
        parents = [h for h in candidates if _matches(h, first)]
        name = _linked_name(parents, relation, first)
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

    provenance = None
    if distinct and len({h["id"] for h in candidates}) > 1:
        provenance = _source_keys(s, candidates, space, shared)
    live = _live(s, candidates, space, shared)
    if provenance is not None:
        live.intersection_update(provenance)
        origins = home_compare._origins([provenance[key] for key in live])
    else:
        origins = {rid: rid for rid, _ in live}
    if distinct:
        for step, rows in zip(steps, rounds, strict=True):
            step["count"] = len({
                origins[h["id"]] for h in rows if (h["id"], h["revision"]) in live
            })
    pool = {}
    for hit in candidates:
        if (hit["id"], hit["revision"]) in live:
            pool.setdefault((hit["id"], hit["location"], hit["quote"]), hit)
    selected = []
    excerpts = {}
    ambiguous = False

    def cite(hit, target):
        # A single excerpt can support multiple requested fields. Reuse its
        # citation and retain the original sentences for all those fields.
        for index, (prior, _) in enumerate(selected):
            if hit == prior:
                selected[index] = (prior, None)
                return True
        if len(selected) >= limit:
            return False
        selected.append((hit, target))
        return True

    for index, target in enumerate(targets):
        if mode == "sag2" and chain and index and not selected:
            break  # A withdrawn parent also invalidates a derived lookup.
        matches = []
        for hit in pool.values():
            if not _matches(hit, target):
                continue
            sentence = _sentence(hit, target, linked=bool(chain and mode == "sag2"), cross_check=cross_check)
            if sentence:
                matches.append(hit)
                excerpts[hit["id"], hit["location"], target] = sentence
        if name:
            if index == 0:
                matches = [hit for hit in matches if _linked_name([hit], relation, target) == name]
            else:
                matches = [hit for hit in matches if name in hit["title"] or name in hit["quote"]]
        if not matches:
            gaps.append(question if chain else target)
            continue
        if mode == "rag":
            matches, ambiguous = _specific_matches(matches, target)
            if ambiguous:
                gaps.append("资料中不同对象的答案不一致，请明确要查询的具体对象。")
            elif not matches:
                gaps.append(target)
        if distinct:
            seen = set()
            if selected:
                previous = [h for h, _ in selected]
                matches.sort(key=lambda h: h not in previous)
            for hit in matches:
                origin = origins[hit["id"]]
                if origin not in seen and cite(hit, target):
                    seen.add(origin)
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
            if not cite(best, target):
                gaps.append(question if chain else target)
    hits = [hit for hit, _ in selected]
    sentences = [
        excerpts[hit["id"], hit["location"], target] if target else hit["quote"]
        for hit, target in selected
    ]
    answer = "\n".join(f"[{i}] {line}" for i, line in enumerate(sentences, 1))
    return {
        "space": space,
        "mode": mode,
        "hits": hits,
        "rounds": len(steps),
        "steps": steps,
        "gaps": list(dict.fromkeys(gaps)),
        "ambiguous": ambiguous,
        "answer": answer or "没有找到可核实的原文。",
        "wiki": _wiki(topic, space, hits, sentences) if mode == "wiki" else None,
    }
