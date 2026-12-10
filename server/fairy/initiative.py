"""Owner-scoped idle study and source-bound messages in the original conversation."""

from datetime import datetime, time, timedelta, timezone
import json
import math
import re
from zoneinfo import ZoneInfo

from sqlalchemy import ARRAY, Text, cast, func, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import aliased

from .chat_search import PRIVATE
from .cognition import tokens
from .service import Service, fail
from .store import Record, view


ZONE = ZoneInfo("Asia/Shanghai")
DEFAULTS = dict(enabled=False, reflection_enabled=True, quiet_start="22:00", quiet_end="08:00",
                daily_limit=3, weekly_limit=7, snoozed_until=None)
STUDY = re.compile(r"我(?:还|最近|接下来|正在|打算|准备)?(?:想|要|打算|准备|正在)?(?:学习|学会|研究|了解|练习|练好|弄懂|搞懂|学)|我(?:还)?(?:没弄懂|没搞懂|不太明白)")
STUDY_VERB = r"(?:学习|研究|学)"
STUDY_SOFTENER = r"(?:一下|一学|下(?=$|[：:\s]|怎么|如何|怎样|这个|刚才))"
STUDY_REQUEST = re.compile(
    rf"(?:fairy[，, ]*)?(?:请(?:你)?|你(?:先|去|自己|帮我)|你(?={STUDY_VERB}{STUDY_SOFTENER}))"
    rf"(?:先|去|自己)?{STUDY_VERB}{STUDY_SOFTENER}?[：:\s]*(.*?)", re.I,
)
STUDY_PREVIOUS_TOPIC = re.compile(r"(?:fairy[，, ]*)?(?:请问)?你(?:会不会|能不能|会|能|擅长)(.+?)"
                                  r"(?:吗|嘛|么|呢|呀|啊)?[？?。！!]*", re.I)
OPEN_LOOP = re.compile(r"下次(?:再)?聊|回头(?:再)?聊|(?:还没|尚未)(?:决定|完成|想好|弄明白)|我(?:明天|后天|下周|接下来|打算|准备)(?:要|去|开始|参加|做|练)?")
SENSITIVE = re.compile(r"别记|不要记|别提|不要提|(?:别|不要|不用)(?:再|主动)?跟进|别再聊|不想聊|隐私|秘密|薪资|工资|确诊|诊断|自杀|自残|自伤|住院|生病|抑郁|病情|病人|病历|不想活|绝望|账号|凭证|令牌|授权码|api[-_ ]?key|bearer\s|sk-[a-z\d_-]+", re.I)
OPT_OUT = re.compile(r"(?:请)?(?:不要|别|停止)(?:再)?主动(?:来)?(?:找我|联系我|给我发消息|聊天)[。！! ]*")
SNOOZE = re.compile(r"(?:请)?今天(?:先)?(?:不要|别)(?:再)?(?:主动(?:来)?(?:找我|联系我|给我发消息|聊天)|打扰我)[。！! ]*")
DATA = cast(Record.payload, JSONB)


def _clock(value=None):
    return value or datetime.now(timezone.utc)


def _instant(value):
    try:
        parsed = datetime.fromisoformat(value)
        return parsed if parsed.tzinfo else None
    except (TypeError, ValueError):
        return None


def _records(kind, *conditions):
    return select(Record).where(Record.scope == "owner", Record.kind == kind, *conditions)


def _latest(query):
    return query.order_by(Record.created_at.desc(), Record.id.desc())


def _prefs(s):
    row = s.scalar(_records("initiative_preferences", Record.status == "active"))
    return {**DEFAULTS, **(json.loads(row.payload) if row else {})}


def preferences(db):
    with db.sessions() as s:
        return _prefs(s)


def _set(db, s, changes):
    data = _prefs(s)
    if set(changes) - DEFAULTS.keys():
        fail(422, "unknown_initiative_setting")
    data.update(changes)
    for key in ("quiet_start", "quiet_end"):
        if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", str(data[key])):
            fail(422, "invalid_quiet_hours")
    if not (0 <= data["daily_limit"] <= 3 and 0 <= data["weekly_limit"] <= 21):
        fail(422, "invalid_contact_budget")
    row = s.scalar(_records("initiative_preferences", Record.status == "active"))
    if row:
        row.payload = json.dumps(data)
        row.revision += 1
    else:
        db.add(s, "owner", "initiative_preferences", data)
    db.emit(s, "owner", "initiative.preferences_changed", {"fields":sorted(changes)})
    return data


def set_preferences(db, **changes):
    with db.tx() as s:
        return _set(db, s, changes)


def _tomorrow(current):
    date = current.astimezone(ZONE).date() + timedelta(days=1)
    return datetime.combine(date, time.min, ZONE).astimezone(timezone.utc).isoformat()


def _snooze(db, s, current):
    until = _tomorrow(current)
    if _prefs(s).get("snoozed_until") != until:
        feedback = db.add(s, "owner", "initiative_feedback", {"choice":"snooze_today", "until":until})
        feedback.created_at = current.isoformat()
    return _set(db, s, {"snoozed_until":until})


def snooze_today(db, now=None):
    with db.tx() as s:
        return _snooze(db, s, _clock(now))


def _private(data):
    return (data.get("private") or data.get("sensitive") or data.get("visibility") in ("private", "restricted")
            or data.get("principal") in ("unknown", "device", "assumed")
            or data.get("subject_confidence") in ("unknown", "assumed"))


# Public search rejects possessives because queries leave the device. Local
# owner-only recall permits neutral possessives while retaining the sensitive domains.
LOCAL_PRIVATE = re.compile(PRIVATE.pattern.replace("我[的家们]", "我家"), re.I)


def safe_topic_query(words, limit=200):
    return isinstance(words, str) and 1 < len(words) <= limit and not (
        LOCAL_PRIVATE.search(words) or SENSITIVE.search(words)
    )


def requested_study(text):
    phrase = text.strip().rstrip("。！!？?")
    if phrase.endswith(("吗", "嘛", "么", "没有")):
        return None
    match = STUDY_REQUEST.fullmatch(phrase)
    if not match:
        return None
    topic = re.sub(r"^(?:怎么|如何|怎样)\s*(?=.)", "", match[1].strip().removesuffix("吧")).strip()
    return "" if topic in ("", "这个", "刚才那个", "刚才说的") else topic


def queue_requested_study(db, s, turn, data, topic):
    if not _prefs(s)["reflection_enabled"]:
        return "后台的学习与反思已关闭。开启后，你可以再把想学的主题告诉我。"
    suppressed = _suppressed(s)
    if not eligible_owner_statement(s, turn, suppressed, allow_audio=True):
        return "这条内容不适合加入后台学习。可以只告诉我一个公开的学习主题。"
    sid = data.get("session_id") or "legacy"
    refs = [turn.id, data["evidence_id"]]
    if not topic:
        prior = s.scalar(_owner_turns(sid).where(
            Record.id != turn.id, DATA["model_route"]["provider"].astext.is_distinct_from("initiative")).limit(1))
        origin = eligible_owner_statement(s, prior, suppressed, allow_audio=True)
        if origin and _clock() - _instant(prior.created_at) <= timedelta(minutes=15):
            match = STUDY_PREVIOUS_TOPIC.fullmatch(origin["text"].strip())
            if match:
                topic = match[1].strip()
                refs.extend((prior.id, origin["evidence_id"]))
        if not topic:
            return "你想让我学哪一项？给我一个主题，我就能安排。"
    if not safe_topic_query(topic, 120):
        return "可以换一个简短、公开的学习主题吗？"
    db.add(s, "owner", "chat_reflection", {
        "source_turn_id": turn.id, "source_ids": refs, "session_id": sid,
        "category": "learning", "study_topic": topic,
    }, "pending")
    return f"好，「{topic}」已加入学习队列。我空下来先翻翻本机资料。"


def _suppressed(s):
    policy = s.scalar(_records("memory_policy", Record.status == "active"))
    return set(json.loads(policy.payload).get("suppressed_source_ids", [])) if policy else set()


def eligible_owner_statement(s, turn, suppressed, *, allow_audio=False, limit=200):
    if not turn or turn.kind != "turn" or turn.scope != "owner" or turn.status != "completed" or turn.id in suppressed:
        return None
    data = json.loads(turn.payload)
    if (data.get("owner_chat") is not True or data.get("hidden_roles") or _private(data)
            or data.get("media_type", "text") not in (("text", "audio") if allow_audio else ("text",))
            or data.get("reminder") or data.get("practice")
            or (data.get("model_route") or {}).get("provider") == "initiative"
            or not safe_topic_query(data.get("text"), limit)):
        return None
    sid = data.get("session_id") or "legacy"
    topic = s.get(Record, sid)
    if topic and (topic.scope != "owner" or topic.kind != "chat_session" or topic.status != "active"
                  or _private(json.loads(topic.payload))):
        return None
    if not topic and sid != "legacy":
        return None
    eid = data.get("evidence_id")
    if not eid or eid in suppressed or eid not in data.get("source_ids", []):
        return None
    ev = s.get(Record, eid)
    if not ev or ev.scope != "owner" or ev.kind != "evidence" or not Service(None).source_eligible(ev):
        return None
    original = json.loads(ev.payload)
    if (original.get("speaker") != "owner" or original.get("source_type") != "user_statement"
            or original.get("text") != data["text"] or _private(original)):
        return None
    return data


def _locale_allowed(prefs, current):
    if not prefs["enabled"]:
        return False
    snooze = _instant(prefs.get("snoozed_until"))
    if snooze and current < snooze:
        return False
    local = current.astimezone(ZONE).strftime("%H:%M")
    start, end = prefs["quiet_start"], prefs["quiet_end"]
    quiet = start <= local < end if start <= end else local >= start or local < end
    return not quiet


def observe_completed_turn(db, s, turn, data):
    if data.get("owner_chat") is not True or turn.status != "completed" or data.get("hidden_roles"):
        return
    words = (data.get("text") or "").strip()
    if OPT_OUT.fullmatch(words):
        _set(db, s, {"enabled":False})
        return
    if SNOOZE.fullmatch(words):
        _snooze(db, s, _clock())
        return
    category = "learning" if STUDY.search(words) else "open_loop" if OPEN_LOOP.search(words) else None
    if not category or not _prefs(s)["reflection_enabled"] or not eligible_owner_statement(s, turn, _suppressed(s)):
        return
    # finish_turn is serialized and transitions pending -> completed exactly once.
    db.add(s, "owner", "chat_reflection", {
        "source_turn_id":turn.id, "source_ids":[turn.id, data["evidence_id"]],
        "session_id":data.get("session_id") or "legacy", "category":category,
    }, "pending")


def _live_refs(s, refs, suppressed):
    if not refs or suppressed.intersection(refs):
        return False
    for ref in refs:
        row = s.get(Record, ref)
        if not row or row.scope != "owner" or not Service(None).source_eligible(row):
            return False
    return True


def _owner_turns(sid=None):
    topic = aliased(Record)
    topic_id = func.coalesce(DATA["session_id"].astext, "legacy")
    deleted_topic = select(topic.id).where(
        topic.id == topic_id, topic.scope == "owner", topic.kind == "chat_session",
        topic.status.in_(("deleted", "invalidated")),
    ).correlate(Record).exists()
    hidden = DATA["hidden_roles"].op("?|")(cast(["user", "assistant"], ARRAY(Text)))
    # Exclude erased conversations before sorting. A visible sensitive input
    # still reaches the privacy gate and pauses contact.
    query = _records("turn", Record.status == "completed", DATA["owner_chat"].as_boolean().is_(True),
                     ~deleted_topic, func.coalesce(hidden, False).is_(False))
    if sid:
        query = query.where(topic_id == sid)
    return _latest(query)


def _occupied(s, current):
    latest = s.scalar(_latest(_records("turn", Record.status.in_(("pending", "completed")),
                            DATA["model_route"]["provider"].astext.is_distinct_from("initiative"))).limit(1))
    if not latest:
        return False
    last_activity = _instant(json.loads(latest.payload).get("finished_at")) or _instant(latest.created_at)
    return latest.status == "pending" or current - last_activity < timedelta(minutes=10)


def _reading(s, words, suppressed, *, explicit=False):
    # Local text sources only. Read at most 24 small approved-format documents per idle pass.
    query = _latest(_records("material", Record.status == "active",
                             DATA["source_type"].astext == "user_upload",
                             func.length(DATA["text"].astext) <= 8000)).limit(24)
    matches = []
    for row in s.scalars(query):
        data = json.loads(row.payload)
        if (row.id in suppressed or not Service(None).source_eligible(row) or _private(data)
                or not safe_topic_query(data.get("title", ""))):
            continue
        overlap = tokens(words) & tokens(data["title"])
        exact_topic = explicit and words.casefold() in data["title"].casefold()
        if not exact_topic and len(overlap) < 2 and not any(len(term) >= 3 for term in overlap):
            continue
        body = data.get("text", "")
        if LOCAL_PRIVATE.search(body.replace("\n", " ")) or SENSITIVE.search(body):
            continue
        sentences = [line.strip() for line in re.split(r"(?<=[。！？.!?])|\n", body) if safe_topic_query(line.strip(), 140)]
        for line in sentences:
            common = tokens(line) & tokens(words)
            if common:
                matches.append((len(overlap) + len(common), row.id, line))
    return max(matches, default=None)


def _retire(row):
    row.status = "invalidated"
    row.payload = "{}"
    row.revision += 1


def reflect_idle(db, now=None):
    current = _clock(now)
    with db.tx() as s:
        if not _prefs(s)["reflection_enabled"] or _occupied(s, current):
            return 0
        config = s.scalar(_records("config", Record.status == "active"))
        cfg = json.loads(config.payload) if config else {}
        cap = min(3, cfg.get("daily_minutes", 45), cfg.get("autonomy_daily_items", 10),
                  cfg.get("autonomy_daily_minutes", 30))
        midnight = datetime.combine(current.astimezone(ZONE).date(), time.min, ZONE).astimezone(timezone.utc)
        count = s.scalar(select(func.count()).select_from(Record).where(Record.scope == "owner",
            Record.kind == "chat_reflection", DATA["reflected_at"].astext >= midnight.isoformat()))
        if count >= cap:
            return 0
        suppressed = _suppressed(s)
        for row in s.scalars(_latest(_records("chat_reflection", Record.status == "pending")).limit(8)):
            data = json.loads(row.payload)
            source = s.get(Record, data["source_turn_id"])
            origin = eligible_owner_statement(s, source, suppressed, allow_audio=bool(data.get("study_topic")))
            if (not origin or not _live_refs(s, data["source_ids"], suppressed)
                    or current - _instant(source.created_at) > timedelta(days=7)):
                _retire(row)
                continue
            words = data.get("study_topic", origin["text"])
            if data.get("study_topic"):
                # Re-read explicit instructions queued by older versions.
                corrected = requested_study(origin.get("asr_text") or origin["text"])
                if corrected and safe_topic_query(corrected, 120):
                    words = data["study_topic"] = corrected
            reading = _reading(s, words, suppressed, explicit=bool(data.get("study_topic"))) if data["category"] == "learning" else None
            data.update(quote=words, reflected_at=current.isoformat(),
                        observation=("已核对本机资料，暂未找到相关原文。" if data.get("study_topic")
                                     else "对方提到想学的方向，还需要确认具体难点。" if data["category"] == "learning"
                                     else "对方提到一件还有下文的事，结果待确认。"),
                        question="哪一步最想先弄明白？" if data["category"] == "learning" else "这件事后来有新进展吗？")
            if reading:
                _, material_id, excerpt = reading
                data["source_ids"].append(material_id)
                data.update(material_id=material_id, material_revision=s.get(Record, material_id).revision, observation="已从本机材料找到相关原句：「" + excerpt + "」",
                            question="结合这段材料，哪一步还需要一起核对？")
            row.status = "active"
            row.revision += 1
            candidate = db.add(s, "owner", "autonomy_candidate", {
                "type":"learning" if data["category"] == "learning" else "reflection",
                "origin":"chat_reflection", "status":"proposed", "dedupe_key":"reflection:" + row.id,
                "title":("聊天交代的学习" if data.get("study_topic") else
                         "继续学习" if data["category"] == "learning" else "回顾约定") + " · " + words,
                "reason":data["observation"], "question":data["question"], "estimated_minutes":5,
                "success_condition":"核对原话和来源后，由主人确认进展。",
                "source_ids":[*data["source_ids"], row.id],
            })
            data["candidate_id"] = candidate.id
            row.payload = json.dumps(data, ensure_ascii=False)
            db.emit(s, "owner", "autonomy.candidate_created", {"id":candidate.id, "type":"chat_reflection"})
            return 1
        return 0


def _reflection_live(s, row, suppressed):
    data = json.loads(row.payload)
    if row.status != "active" or not _live_refs(s, data.get("source_ids"), suppressed):
        return False
    if data.get("material_id") and s.get(Record, data["material_id"]).revision != data.get("material_revision"):
        return False
    candidate = s.get(Record, data["candidate_id"])
    return (candidate and candidate.status == "active" and json.loads(candidate.payload).get("status") != "dismissed"
            and eligible_owner_statement(s, s.get(Record, data["source_turn_id"]), suppressed,
                                         allow_audio=bool(data.get("study_topic"))))


def relevant_reflections(s, session_id, query, limit=2, *, now=None):
    if not query or not _prefs(s)["reflection_enabled"]:
        return []
    sid = session_id or "legacy"
    current = _clock(now)
    rows = _latest(_records("chat_reflection", Record.status == "active", DATA["session_id"].astext == sid,
                           DATA["reflected_at"].astext >= (current - timedelta(days=30)).isoformat())).limit(32)
    results = []
    suppressed = _suppressed(s)
    for row in s.scalars(rows):
        data = view(row)
        overlap = tokens(query) & tokens(data["quote"])
        if not overlap or not _reflection_live(s, row, suppressed):
            continue
        ids = [row.id, data["candidate_id"], *data["source_ids"]]
        if s.get(Record, sid):
            ids.append(sid)
        data["source_revisions"] = {rid:s.get(Record, rid).revision for rid in ids}
        results.append((len(overlap), data))
    results.sort(key=lambda pair: pair[0], reverse=True)
    return [item for _, item in results[:min(2, limit)]]


def revoke_topic(db, s, sid):
    rows = s.scalars(_records("chat_reflection", DATA["session_id"].astext == sid,
                             Record.status.in_(("active", "pending")))).all()
    outgoing = s.scalars(_records("turn", DATA["session_id"].astext == sid,
                          DATA["model_route"]["provider"].astext == "initiative", Record.status == "completed")).all()
    for row in [*rows, *outgoing]:
        _retire(row)
    revoke_derived(db, s, [row.id for row in [*rows, *outgoing]])


def revoke_derived(db, s, ids):
    """Erase derived copies when a visible message is hidden or its topic is deleted."""
    affected = set(ids)
    while affected:
        rows = s.scalars(select(Record).where(Record.scope == "owner",
            Record.kind.in_(("chat_reflection", "autonomy_candidate", "goal", "turn", "initiative_delivery")),
            Record.status.not_in(("deleted", "invalidated")), DATA["source_ids"].op("?|")(
                cast(sorted(affected), ARRAY(Text))))).all()
        affected = set()
        for row in rows:
            data = json.loads(row.payload)
            if row.kind == "turn" and (data.get("model_route") or {}).get("provider") != "initiative":
                continue
            if row.kind == "autonomy_candidate" and data.get("origin") != "chat_reflection":
                continue
            if row.kind == "goal" and not any(
                s.scalar(_records("chat_reflection", Record.id == ref)) for ref in data.get("source_ids", [])
            ):
                continue
            _retire(row)
            affected.add(row.id)


def _budget(s, prefs, current, last_owner):
    today = current.astimezone(ZONE).date()
    monday = today - timedelta(days=today.weekday())
    start = datetime.combine(monday, time.min, ZONE).astimezone(timezone.utc)
    rows = s.scalars(_latest(_records("initiative_attempt", Record.created_at >= start.isoformat()))).all()
    if len(rows) >= prefs["weekly_limit"]:
        return False
    today_count = sum(_instant(row.created_at).astimezone(ZONE).date() == today for row in rows)
    if today_count >= prefs["daily_limit"]:
        return False
    last_reply = _instant(last_owner.created_at)
    unanswered = s.scalars(_latest(_records("initiative_attempt", Record.created_at > last_reply.isoformat())).limit(12)).all()
    if unanswered:
        snoozes = s.scalar(select(func.count()).select_from(Record).where(
            Record.scope == "owner", Record.kind == "initiative_feedback", Record.created_at > last_reply.isoformat()))
        delay = timedelta(minutes=2 ** min(len(unanswered) + snoozes, 12))
        if current < _instant(unanswered[0].created_at) + delay:
            return False
    return True


def _unused(s, key):
    return not s.scalar(_records("initiative_attempt", DATA["key"].astext == key).limit(1))


def _suggestion(s, current, last_owner, suppressed):
    sid = json.loads(last_owner.payload).get("session_id") or "legacy"
    today = current.astimezone(ZONE).date()
    cards = _latest(_records("card", Record.status == "active", DATA["subtype"].astext == "anniversary")).limit(64)
    for card in s.scalars(cards):
        data = json.loads(card.payload)
        stamp = _instant(data.get("remind_at"))
        title = data.get("title")
        local_date = stamp.astimezone(ZONE) if stamp else None
        if (not local_date or local_date.date() > today or local_date.month != today.month
                or local_date.day != today.day or local_date.time() > current.astimezone(ZONE).time() or _private(data)
                or not safe_topic_query(title) or not _live_refs(s, [card.id], suppressed)):
            continue
        topic = data.get("session_id") or sid
        source = s.scalar(_owner_turns(topic).limit(1))
        key = f"anniversary:{card.id}:{today}"
        if source and eligible_owner_statement(s, source, suppressed) and _unused(s, key):
            return source, dict(key=key, trigger="anniversary", source_id=card.id, reason="你设的纪念日是今天。",
                                reply=f"今天是你记下的「{title}」。想聊聊这个日子吗？", refs=[card.id])
    query = _latest(_records("chat_reflection", Record.status == "active",
                    DATA["reflected_at"].astext >= (current - timedelta(days=7)).isoformat())).limit(24)
    if _prefs(s)["reflection_enabled"]:
        for reflection in s.scalars(query):
            data = json.loads(reflection.payload)
            source = s.get(Record, data["source_turn_id"])
            if not source or not timedelta(hours=2) <= current - _instant(source.created_at) <= timedelta(days=7):
                continue
            key = "open_loop:" + source.id
            latest = s.scalar(_owner_turns(data["session_id"]).limit(1))
            if latest != source or not _unused(s, key) or not _reflection_live(s, reflection, suppressed):
                continue
            if data.get("study_topic"):
                return source, dict(key=key, trigger="open_loop", source_id=source.id,
                                    reason="后台已核对这次聊天交代的学习主题。",
                                    reply=f"你让我学的「{data['study_topic']}」，我查过本机资料了。{data['observation']}",
                                    refs=[reflection.id, *data["source_ids"]])
            reading = (" " + data["observation"] + "。") if data.get("material_id") else ""
            return source, dict(key=key, trigger="open_loop", source_id=source.id,
                                reason="你在这次聊天里提到还有想继续的事。",
                                reply=f"上次你说「{data['quote']}」。{reading}{data['question']}",
                                refs=[reflection.id, *data["source_ids"]])
    # The 30-day decay constant and 5-event prior follow the relationship view.
    # New conversations reduce the expected interval; elapsed time uses the real clock.
    age = current - _instant(last_owner.created_at)
    if not timedelta(days=3) <= age <= timedelta(days=90):
        return None
    history = s.scalars(_owner_turns().limit(64))
    weight = sum(math.exp(-max(0, (current - _instant(row.created_at)).days) / 30)
                 for row in history if eligible_owner_statement(s, row, suppressed))
    closeness = weight / (weight + 5)
    key = "relationship_gap:" + last_owner.id
    if age >= timedelta(days=30 * (1 - closeness)) and _unused(s, key):
        return last_owner, dict(key=key, trigger="relationship_gap", source_id=last_owner.id,
                                reason=f"距离我们上次聊天已经有 {age.days} 天了。",
                                reply=f"距离上次聊天有 {age.days} 天了。最近过得怎么样？", refs=[])
    return None


def publish_due(db, now=None):
    current = _clock(now)
    with db.tx() as s:
        prefs = _prefs(s)
        if not _locale_allowed(prefs, current) or _occupied(s, current):
            return None
        owner = s.scalar(_owner_turns().limit(1))
        suppressed = _suppressed(s)
        if not eligible_owner_statement(s, owner, suppressed) or not _budget(s, prefs, current, owner):
            return None
        proposal = _suggestion(s, current, owner, suppressed)
        if not proposal:
            return None
        origin, item = proposal
        data = json.loads(origin.payload)
        sid = data.get("session_id") or "legacy"
        source_ids = list(dict.fromkeys([origin.id, data["evidence_id"], *item["refs"]]))
        route = dict(provider="initiative", trigger=item["trigger"], source_turn_id=origin.id,
                     source_id=item["source_id"], reason=item["reason"])
        turn = db.add(s, "owner", "turn", dict(text="", reply=item["reply"], session_id=sid,
                      hidden_roles=["user"], routing="local_only", generation=1,
                      source_ids=source_ids, model_route=route, finished_at=current.isoformat()), "completed")
        turn.created_at = current.isoformat()
        # Keep a content-free dispatch ledger when a message is hidden or evidence is erased.
        attempt = db.add(s, "owner", "initiative_attempt", {"key":item["key"]})
        attempt.created_at = current.isoformat()
        delivery = db.add(s, "owner", "initiative_delivery", {"turn_id":turn.id,
                          "session_id":sid, "source_ids":[turn.id]}, "queued")
        delivery.created_at = current.isoformat()
        db.emit(s, "owner", "initiative.created", {"turn_id":turn.id, "session_id":sid, "source_turn_id":origin.id})
        db.emit(s, "owner", "turn.completed", {"turn_id":turn.id, "action_executed":False})
        return turn.id


def _visible_contact(s, row):
    if not row or row.scope != "owner" or row.kind != "turn" or row.status != "completed":
        return None
    data = json.loads(row.payload)
    route = data.get("model_route") or {}
    suppressed = _suppressed(s)
    if (route.get("provider") != "initiative" or "assistant" in data.get("hidden_roles", [])
            or not _live_refs(s, data.get("source_ids"), suppressed)
            or not eligible_owner_statement(s, s.get(Record, route["source_turn_id"]), suppressed)):
        return None
    for ref in data["source_ids"]:
        source = s.get(Record, ref)
        if source.kind == "chat_reflection" and not _reflection_live(s, source, suppressed):
            return None
    return dict(turn_id=row.id, session_id=data["session_id"], created_at=row.created_at,
                trigger=route["trigger"], source_id=route["source_id"], source_turn_id=route["source_turn_id"],
                reason=route["reason"], message=data["reply"])


def deliverable(s, turn_id, *, now=None):
    current = _clock(now)
    row = s.get(Record, turn_id)
    if not _locale_allowed(_prefs(s), current) or not _visible_contact(s, row):
        return False
    if not timedelta(0) <= current - _instant(row.created_at) <= timedelta(minutes=30):
        return False
    if _occupied(s, current):
        return False
    latest = s.scalar(_owner_turns().limit(1))
    return bool(latest and _instant(latest.created_at) <= _instant(row.created_at))


def feed(db, limit=30):
    with db.sessions() as s:
        query = _latest(_records("turn", Record.status == "completed", DATA["model_route"]["provider"].astext == "initiative"))
        found = []
        for row in s.scalars(query.limit(min(100, limit) * 3)):
            item = _visible_contact(s, row)
            if item:
                found.append(item)
            if len(found) == limit:
                break
        return found
