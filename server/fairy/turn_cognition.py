"""Bounded local attention choices. Persist references and decisions, never a second transcript."""
from dataclasses import dataclass
from datetime import datetime
import json
import math
import re

from sqlalchemy import select, text as sql

from .cognition import explicit_recall, relevance
from .history_claims import current_history_claim
from .initiative import eligible_owner_statement, relevant_reflections, safe_topic_query
from .store import Record, view
from .seeds import project_seeds
from . import growth, live_priority


def initial_decision(evidence_id, channel, question):
    lookup = explicit_recall(question)
    return {
        "perception": {"channel": channel, "evidence_id": evidence_id},
        "workspace": {"focus": "核对已有记录" if lookup else "回应当前输入", "source_ids": [],
                      "selected": [{"ref": evidence_id, "kind": "input"}],
                      "threshold": .55, "deferred_count": 0},
        "self": {"stance": "按原话核实" if lookup else "直接回应"},
        "consolidated": {"mode": "仅本轮输入", "memory_ids": [], "episode_turn_id": None,
                         "reflection_ids": []},
    }


# Extract literal topical anchors. An introductory phrase or question ending alone
# must never summon a different conversation. Longer input is sampled evenly.
_FILLER = re.compile(
    r"今天|昨天|明天|最近|以前|上次|之前|当时|刚才|我们|你们|大家|一起来|一起|来看看|看看|看一下|"
    r"请问|帮我|请帮忙|能不能|能否|可以|怎么|什么|哪个|多少|为什么|有没有|记得|说过|聊过|"
    r"那个|这个|那件事|这件事|再说|还想|我的|你的|我想|我在|我会|我把|我和|我去|值得|还要|"
    r"\b(?:about|again|before|could|does|from|have|please|remember|should|that|this|"
    r"today|together|want|what|when|where|with|would|yesterday|your)\b", re.I
)


def topical_anchors(query):
    if not safe_topic_query(query, 512):
        return []
    parts = _FILLER.sub(" ", query[:512].casefold())
    anchors = []
    width = 3 if explicit_recall(query) else 4
    for run in re.findall(r"[\u3400-\u9fff]+|[a-z][a-z0-9_-]{3,}", parts):
        if run.isascii():
            if len(run) >= 5:
                anchors.append(run)
        else:
            anchors.extend(run[i:i + width] for i in range(len(run) - width + 1))
    anchors = list(dict.fromkeys(anchors))
    if len(anchors) > 12:
        anchors = [anchors[i * (len(anchors) - 1) // 11] for i in range(12)]
    return anchors


def prior_episode(session, service, turn, query, anchors):
    # Each indexed literal gets a small candidate budget so a stream of unrelated
    # recent turns cannot crowd an older named event out of recall.
    rows = session.execute(sql("""
        WITH hits AS (
            SELECT hit.turn_id, hit.session_id, hit.created_at, cue FROM unnest(CAST(:anchors AS text[])) cue
            CROSS JOIN LATERAL (
                SELECT m.turn_id,m.session_id,m.created_at FROM chat_messages m
                JOIN records t ON t.id=m.turn_id
                WHERE m.role='user' AND m.type IN ('text','audio')
                    AND m.session_id<>:topic AND t.scope='owner' AND t.kind='turn' AND t.status='completed'
                    AND t.payload::jsonb#>>'{model_route,provider}' IS DISTINCT FROM 'language'
                    AND t.payload::jsonb#>'{model_route,language_hint}' IS DISTINCT FROM 'true'::jsonb
                    AND (t.payload::jsonb->'owner_chat'='true'::jsonb OR (
                        NOT t.payload::jsonb ? 'owner_chat' AND EXISTS (
                            SELECT 1 FROM records c WHERE c.id=t.payload::jsonb->>'history_claim'
                                AND c.kind='history_claim' AND c.scope='owner' AND c.status='active')))
                    AND history_bigrams(m.content || ' ' || coalesce(m.asr_text,'')) @> history_bigrams(cue)
                    AND strpos(lower(m.content),cue)>0 AND length(m.content)<=500
                ORDER BY m.created_at DESC,m.turn_id DESC LIMIT 8
            ) hit
        ) SELECT turn_id,session_id FROM hits GROUP BY turn_id,session_id
          ORDER BY count(*) DESC,max(created_at) DESC,turn_id DESC LIMIT 12
    """), {"anchors": anchors, "topic": turn.get("session_id") or "legacy"})
    suppressed = set(json.loads(service.policy(session).payload)["suppressed_source_ids"])
    for hit in rows:
        row = session.get(Record, hit.turn_id)
        if not service.source_eligible(row):
            continue
        data = json.loads(row.payload)
        claim = None
        if data.get("owner_chat") is True:
            data = eligible_owner_statement(session, row, suppressed, allow_audio=True, limit=500)
            if not data:
                continue
        else:
            claim = current_history_claim(session, row, data.get("history_claim"))
            if not claim:
                continue
        route = data.get("model_route") or {}
        words = data["text"]
        if (data.get("retried_by") or words == query or words.rstrip().endswith(("?", "？"))
                or (not claim and route.get("provider") != "ollama") or route.get("attachment_source_turn_id")
                or data.get("asr_text") not in (None, words)):
            continue
        topic = session.get(Record, hit.session_id)
        evidence = session.get(Record, data["evidence_id"])
        revisions = {row.id: row.revision, evidence.id: evidence.revision}
        if claim:
            revisions[claim.id] = claim.revision
        if topic:
            revisions[topic.id] = topic.revision
        if set(revisions) & suppressed:
            continue
        return ({"kind": "prior_owner_statement", "quote": words, "as_of": row.created_at},
                row.id, revisions)
    return None


@dataclass
class Candidate:
    ref: str
    entry: dict
    strength: float
    revisions: dict
    seed: str | None = None


def _clip(value):
    return min(1., max(0., value))


def workspace_threshold(workload, risk):
    return round(.55 + .08 * _clip(((workload or 0) - .45) / .55)
                 - .06 * _clip(((risk or 0) - .65) / .35), 3)


def carry_bonus(previous_score, elapsed):
    if elapsed is None or not 0 <= elapsed <= 300:
        return 0.
    return .12 * math.exp(-math.log(2) * elapsed / 90) * previous_score


def _carry(session, turn, entries):
    recent = next((e for e in reversed(entries) if e["kind"] == "recent_dialogue"), None)
    if not recent or not recent.get("created_at"):
        return {}
    elapsed = (datetime.fromisoformat(turn["created_at"]) - datetime.fromisoformat(recent["created_at"])).total_seconds()
    if not 0 <= elapsed <= 300:
        return {}
    row = session.get(Record, recent["turn_id"])
    if not row:
        return {}
    previous = json.loads(row.payload).get("cognition", {}).get("workspace", {}).get("selected", [])
    return {item["ref"]: carry_bonus(item["score"], elapsed) for item in previous if "score" in item}


def _consolidate(session, service, candidates, query, snapshot):
    """A repeated personal statement occupies one slot. All witnesses stay revocable."""
    items = {c.ref: c for c in candidates if c.entry["kind"] == "quoted_memory"
             and c.entry.get("subject") in ("owner", "assistant")}
    if len(items) < 2 or growth.settings(session)[0] == "off":
        return
    rows = session.scalars(select(Record).where(Record.id.in_(items), Record.kind == "memory"))
    current = [view(r) for r in rows if snapshot.get(r.id) == r.revision and service.source_eligible(r)]
    suppressed = json.loads(service.policy(session).payload)["suppressed_source_ids"]
    for seed in project_seeds(session, service, current, suppressed, visible_source_ids=snapshot, personal=True):
        group = sorted((items[key] for key in seed["memory_ids"]), key=lambda c: -c.strength)
        lead = group[0]
        for other in group[1:]:
            candidates.remove(other)
            lead.revisions.update(other.revisions)
        if re.search("这次|这回|今天只|临时|别再|不要|不用|纠正|改成|改为|换成", query):
            continue
        lead.seed = seed["id"]
        lead.entry["independent_support"] = seed["source_count"]


def _compete(candidates, previous, threshold, affect=0):
    ranked = []
    for candidate in candidates:
        kind = candidate.entry["kind"]
        relevant = _clip(candidate.strength)
        goal = kind == "active_goal"
        continuity = previous.get(candidate.ref, 0.)
        # Warm context and reviewed experience break ties. Neither can summon unrelated material.
        support = .08 if candidate.seed else 0.
        if kind == "prior_owner_statement":
            support += .04 * _clip(affect)
        score = _clip(.46 + .32 * relevant + .06 * goal + continuity + support)
        if relevant < .2:
            score = 0.
        ranked.append((score, candidate))
    chosen = []
    seen = set()
    for score, candidate in sorted(ranked, key=lambda item: (-item[0], item[1].ref)):
        if candidate.ref in seen:
            continue
        seen.add(candidate.ref)
        if score >= threshold and len(chosen) < 3:
            chosen.append((candidate, score))
    return chosen, min(8, len(seen) - len(chosen))


def attend(service, turn, query, context, snapshot, *, conversational):
    decision = turn["cognition"]
    workspace, consolidated = decision["workspace"], decision["consolidated"]
    entries = context["entries"]
    workspace["focus"] = context.get("focus", workspace["focus"])
    stance = decision["self"]
    tone = context.get("assistant_expression", {}).get("conversation_tone", {})
    if tone.get("tone"):
        stance["stance"] = tone["tone"]
    elif context.get("source_check"):
        stance["stance"] = "按原话核实"

    anchors = topical_anchors(query) if conversational and not context.get("query_subject") else []
    same_topic = any(e["kind"] == "recent_dialogue" and any(a in e["user"].casefold() for a in anchors)
                     for e in entries)
    required, candidates, candidate_refs = [], [], set()
    with service.db.sessions() as session:
        session.execute(sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        previous = _carry(session, turn, entries)
        for entry in entries:
            kind = entry["kind"]
            if kind == "active_goal":
                ref, = entry["source_ids"]
                refs = context.get("goal_source_ids", [ref])
                strength = relevance(query[:512], entry["title"][:500])
            elif (kind == "quoted_memory" and entry.get("recall_mode") == "spontaneous"
                  and not context.get("query_subject")):
                ref = entry["id"]
                refs = [ref, *entry["source_ids"]]
                strength = context.get("memory_relevance", {}).get(ref, 0.)
            else:
                required.append(entry)
                continue
            revisions = {key: snapshot[key] for key in refs if key in snapshot}
            candidate_refs.update(revisions)
            candidates.append(Candidate(ref, entry, strength, revisions))

        if conversational and not context.get("query_subject"):
            _consolidate(session, service, candidates, query, snapshot)
            for r in relevant_reflections(session, turn.get("session_id"), query,
                                          for_chat=not turn.get("call_only")):
                if ((r.get("study_topic") and r["study_topic"].casefold() in query.casefold())
                        or any(a in r["quote"].casefold() for a in anchors)):
                    entry = {"kind": "chat_reflection", "observation": r["observation"], "quote": r["quote"]}
                    candidates.append(Candidate(r["id"], entry, relevance(query, r["quote"]), r["source_revisions"]))
            if anchors and not same_topic:
                episode = prior_episode(session, service, turn, query, anchors)
                if episode:
                    entry, origin, revisions = episode
                    candidates.append(Candidate(origin, entry, relevance(query, entry["quote"]), revisions))

    # Confirmed facts explicitly requested, world claims, and the chronological
    # dialogue are independent of the optional attention slots.
    for entry in required:
        candidate_refs.difference_update(entry.get("source_ids", []))
        candidate_refs.discard(entry.get("id"))
        candidate_refs.discard(entry.get("turn_id"))
    original_revisions = {ref: snapshot.pop(ref) for ref in candidate_refs}
    claims = [e for e in required if e["kind"] == "world_claim"]
    if claims:
        workspace["world"] = sorted({e.get("assessment", "reported") for e in claims})
    workload = context.get("workload")
    if workload is None and candidates:
        workload = float(live_priority.host_pressure())
    threshold = workspace_threshold(workload, context.get("reaction_risk"))
    selected, deferred = _compete(candidates, previous, threshold, tone.get("strength", 0))
    workspace.update(threshold=threshold, deferred_count=deferred)
    workspace["source_ids"] = [e["turn_id"] for e in required if e["kind"] == "recent_dialogue"][-3:]
    chosen_entries = []
    for candidate, score in selected:
        kind = candidate.entry["kind"]
        workspace["selected"].append({"ref": candidate.ref, "kind": kind, "score": round(score, 6)})
        if candidate.seed:
            consolidated.setdefault("seed_ids", []).append(candidate.seed)
        chosen_entries.append(candidate.entry)
        for ref, revision in candidate.revisions.items():
            snapshot.setdefault(ref, original_revisions.get(ref, revision))
        if kind == "prior_owner_statement":
            consolidated["episode_turn_id"] = candidate.ref
        elif kind == "chat_reflection":
            consolidated["reflection_ids"].append(candidate.ref)
        elif kind == "active_goal":
            workspace["source_ids"].append(candidate.ref)
    context["entries"] = required + chosen_entries
    consolidated["memory_ids"] = [e["id"] for e in context["entries"] if e["kind"] == "quoted_memory"][:4]
    if workspace["focus"] == "继续相关的进行中目标" and not any(e["kind"] == "active_goal" for e in chosen_entries):
        workspace["focus"] = "回应当前输入"
    if consolidated["episode_turn_id"]:
        consolidated["mode"] = "过往对话原话"
        if workspace["focus"] == "回应当前输入":
            workspace["focus"] = "联系相关的过往对话"
    elif consolidated["reflection_ids"]:
        consolidated["mode"] = "相关的学习观察"
    elif consolidated["memory_ids"]:
        consolidated["mode"] = "已审阅记忆"
    elif workspace["source_ids"]:
        consolidated["mode"] = "当前话题"
    context["focus"] = workspace["focus"]
    context["turn_attention"] = {"stance": stance["stance"], "recall": consolidated["mode"]}
    return decision


_FAST_FOCUS = {"capabilities": "说明可用能力", "reminders": "核对提醒安排", "cards": "查询卡片",
               "iphone_location": "回应当前位置", "verified_tools": "核对只读结果",
               "local_file": "核对附件原文", "searxng": "核对公开搜索结果", "open-meteo": "核对天气预报", "weatherkit": "核对 Apple 天气",
               "local_tts": "生成语音答复", "learning": "处理学习请求"}


def finish_decision(decision, focus, metadata, reminder, snapshot):
    workspace = decision["workspace"]
    route_focus = _FAST_FOCUS.get((metadata or {}).get("provider"))
    if (metadata or {}).get("reply_type") == "audio" or (metadata or {}).get("voice_error"):
        route_focus = "生成语音答复"
    if reminder:
        route_focus = {"note": "记录便笺", "approval": "等待主人确认", "anniversary": "安排纪念日",
                       "todo": "整理待办"}.get(reminder.get("subtype"), "处理本轮提醒")
    workspace["focus"] = focus or route_focus or workspace["focus"]
    if route_focus:
        decision["self"]["stance"] = "依据工具回执回应"
        workspace["source_ids"] = list(snapshot or {})[:4]
    from .awareness import task_summary
    if task := task_summary(metadata, reminder):
        workspace["task"] = task
        if (metadata or {}).get("v18_task"):
            workspace["focus"] = task["goal"]
    for field, key in (("review_level", "review"), ("world_review", "world_review"),
                       ("read_attempts", "read_attempts"), ("comparison", "comparison")):
        if field in (metadata or {}):
            decision["self"][key] = metadata[field]
    return workspace["focus"]
