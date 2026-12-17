"""Owner-scoped idle study and source-bound messages in the original conversation."""

from datetime import datetime, time, timedelta, timezone
import json
import math
import re
from zoneinfo import ZoneInfo

from sqlalchemy import ARRAY, Text, cast, func, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import aliased

from .chat_capabilities import asks_about_singing_study
from .chat_search import PRIVATE
from .cognition import tokens
from .service import Service, fail
from .store import Record, view


DELIVERY_WINDOW = timedelta(minutes=30)
ZONE = ZoneInfo("Asia/Shanghai")
DEFAULTS = dict(enabled=False, reflection_enabled=True, share_experiences=True, contact_mode="limited",
                quiet_mode="fixed", quiet_start="22:00", quiet_end="08:00",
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
CALL_EXPERIENCE = re.compile(r"(?:我|我们)(?:今天|昨天|上次|上周|最近)(?:去了|参加了|试了|第一次|遇到|完成了|看了|听了|聊了|练了)")
CALL_PLAN_DETAIL = re.compile(r"^(?:我|我们)(?:最近|接下来|明天|后天|下周)?(?:准备|打算|想要?|要|计划)(?:要)?([^，。；！？,;!?]{2,38})")
CALL_PROGRESS = re.compile(r"(?:已经|剛剛|刚刚|后来|後來)|(?:练会|練會|完成|搞定|取消|决定好|決定好|还没|還沒)(?:了|呢|$)")
CALL_SHORT_ANSWER = re.compile(
    r"(?:[嗯哦啊][，、,\s]*)?(?:那件事[，,\s]*)?(?:[已巳][经經])?"
    r"(?:[还還][没沒](?:有|呢)?|[还還]在做|(?:完成|搞定|取消|[练練][会會]|[决決]定好)了)[。！!]*"
)
CALL_PAUSE = re.compile(r"(?:请|請)?(?:先)?(?:别|別|不要)(?:再|主动|主動)?(?:问了|問了|追问|追問|说话|說話)|(?:让我|讓我)(?:先)?(?:安静|安靜|静一静|靜一靜)(?:一会儿|一會兒|一下)?")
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


def preference_state(s):
    row = s.scalar(_records("initiative_preferences", Record.status == "active"))
    return {**DEFAULTS, **(json.loads(row.payload) if row else {})}, row.revision if row else 0


def _prefs(s):
    return preference_state(s)[0]


def preferences(db):
    with db.sessions() as s:
        return _prefs(s)


def _set(db, s, changes):
    data = _prefs(s)
    if set(changes) - DEFAULTS.keys():
        fail(422, "unknown_initiative_setting")
    data.update(changes)
    if data["contact_mode"] not in ("limited", "adaptive"):
        fail(422, "invalid_contact_mode")
    if data["quiet_mode"] not in ("fixed", "adaptive", "off"):
        fail(422, "invalid_quiet_mode")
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
        if (origin and (data.get("call_only") or not origin.get("call_only"))
                and timedelta(0) <= _clock() - _instant(prior.created_at) <= timedelta(minutes=15)):
            words = origin["text"].strip()
            if asks_about_singing_study(words):
                topic = "唱歌"
            elif match := STUDY_PREVIOUS_TOPIC.fullmatch(words):
                topic = match[1].strip()
            if topic:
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


def eligible_owner_statement(s, turn, suppressed, *, allow_audio=False, limit=200, allow_todo=False, allow_brief=False):
    if not turn or turn.kind != "turn" or turn.scope != "owner" or turn.status != "completed" or turn.id in suppressed:
        return None
    data = json.loads(turn.payload)
    receipt = data.get("reminder") or {}
    todo = (allow_todo and receipt.get("subtype") == "todo"
            and receipt.get("state") in ("created", "rescheduled"))
    provider = (data.get("model_route") or {}).get("provider")
    words = data.get("text")
    brief = allow_brief and provider == "home" and (data.get("model_route") or {}).get("brief_request") is True
    if (brief and words == "好" and (data["model_route"].get("weather_draft") or
            data["model_route"].get("daily_brief") is True and data["model_route"].get("brief_schedule"))):
        # This may also be an incomplete reply in a weather draft. It cannot
        # authorize saving a city or become a subscription on its own.
        # Evidence is still checked against the verbatim statement below.
        words = "确认"
    if brief and data["model_route"].get("weather_draft") and isinstance(words, str):
        from . import brief_intent

        # Validate the closed grammar before treating a deictic city request as
        # a local continuation. Raw owner words still never leave the service.
        if brief_intent.weather_command(brief_intent.normalize(words)):
            words = words.replace("我的位置", "本地").replace("附近", "本地")
    if (todo or brief) and isinstance(words, str):
        # Digital clock punctuation in an explicit schedule is not a URL.
        clock_colon = r"(?<=\d)[ \t]*[:：][ \t]*(?=\d{2}(?!\d))" if brief else r"(?<=\d):(?=\d{2}(?!\d))"
        words = re.sub(clock_colon, "时", words).replace("待办:", "待办，")
    if (data.get("owner_chat") is not True or data.get("hidden_roles") or _private(data)
            or data.get("media_type", "text") not in (("text", "audio") if allow_audio or todo else ("text",))
            or data.get("practice") or provider == "initiative"
            or (data.get("model_route") or {}).get("contact_status")
            or (data.get("model_route") or {}).get("action_check") or (provider == "home" and not brief)
            or (not todo and (receipt or provider in ("cards", "reminders", "card_layout", "card_style")))
            or not safe_topic_query(words, limit)):
        return None
    return _visible_statement(s, data, suppressed)


def _visible_statement(s, data, suppressed):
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


def _quiet_window(prefs, current):
    if prefs.get("quiet_mode") == "off":
        return False
    local = current.astimezone(ZONE).strftime("%H:%M")
    start, end = prefs["quiet_start"], prefs["quiet_end"]
    return start <= local < end if start <= end else local >= start or local < end


def _pause_reason(prefs, current, s=None, *, allow_chat=True):
    if not prefs["enabled"]:
        return "disabled"
    snooze = _instant(prefs.get("snoozed_until"))
    if snooze and current < snooze:
        return "snoozed"
    quiet = _quiet_window(prefs, current)
    if prefs.get("quiet_mode") == "adaptive" and s is not None and (not quiet or allow_chat):
        from .contact_quiet import pause

        blocked = pause(s, current, quiet)
        if quiet and not blocked and prefs.get("contact_mode") != "adaptive":
            # Adaptive contact already enforces this in contact_rhythm.pause.
            from .contact_availability import busy_until

            if busy_until(s, current):
                return "busy"
        return blocked
    return "quiet" if quiet else None


def _locale_allowed(prefs, current, s=None):
    return _pause_reason(prefs, current, s) is None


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


def _live_refs(s, refs, suppressed, *, for_chat=False):
    if not refs or suppressed.intersection(refs):
        return False
    for ref in refs:
        row = s.get(Record, ref)
        if not row or row.scope != "owner" or not Service(None).source_eligible(row):
            return False
        if for_chat and row.kind == "turn" and json.loads(row.payload).get("call_only"):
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


def _chat_turns(sid=None):
    # Mobile calls carry ASR text in ordinary turn records, but no transcript in chat.
    return _owner_turns(sid).where(DATA["call_only"].astext.is_distinct_from("true"),
                                   DATA["model_route"]["provider"].astext.is_distinct_from("card_style"))


def _occupied(s, current):
    latest = s.scalar(_latest(_records("turn", Record.status.in_(("pending", "completed")),
                            DATA["model_route"]["provider"].astext.is_distinct_from("reminder_due"),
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


def retire_contact(s, turn):
    """Withdraw the chat projection and delivery, preserving the content-free rate ledger."""
    _retire(turn)
    for delivery in s.scalars(_records("initiative_delivery", DATA["turn_id"].astext == turn.id)):
        _retire(delivery)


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
            if data.get("call_topic"):
                data.update(quote=data["call_topic"], observation=f"对方在后来的通话中补充：「{origin['text']}」",
                            question="接下来聊到这件事时，先接上对方已经说明的进展。")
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
                         "继续学习" if data["category"] == "learning" else
                         "整理通话进展" if data["category"] == "experience" else "回顾约定") + " · " + words,
                "reason":data["observation"], "question":data["question"], "estimated_minutes":5,
                "success_condition":"核对原话和来源后，由主人确认进展。",
                "source_ids":[*data["source_ids"], row.id],
            })
            data["candidate_id"] = candidate.id
            row.payload = json.dumps(data, ensure_ascii=False)
            db.emit(s, "owner", "autonomy.candidate_created", {"id":candidate.id, "type":"chat_reflection"})
            return 1
        return 0


def _reflection_live(s, row, suppressed, *, for_chat=False):
    data = json.loads(row.payload)
    if row.status != "active" or not _live_refs(s, data.get("source_ids"), suppressed, for_chat=for_chat):
        return False
    if data.get("material_id") and s.get(Record, data["material_id"]).revision != data.get("material_revision"):
        return False
    candidate = s.get(Record, data["candidate_id"])
    return (candidate and candidate.status == "active" and json.loads(candidate.payload).get("status") != "dismissed"
            and eligible_owner_statement(s, s.get(Record, data["source_turn_id"]), suppressed,
                                         allow_audio=bool(data.get("study_topic"))))


def relevant_reflections(s, session_id, query, limit=2, *, now=None, for_chat=False):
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
        if not overlap or not _reflection_live(s, row, suppressed, for_chat=for_chat):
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
                          DATA["model_route"]["provider"].astext.in_(("initiative", "reminder_due")),
                          Record.status == "completed")).all()
    calls = s.scalars(_records("call_followup", DATA["session_id"].astext == sid,
                             Record.status.not_in(("invalidated", "deleted")))).all()
    for row in [*rows, *outgoing, *calls]:
        _retire(row)
    revoke_derived(db, s, [row.id for row in [*rows, *outgoing, *calls]])


def revoke_derived(db, s, ids):
    """Erase derived copies when a visible message is hidden or its topic is deleted."""
    affected = set(ids)
    while affected:
        rows = s.scalars(select(Record).where(Record.scope == "owner",
            Record.kind.in_(("chat_reflection", "autonomy_candidate", "goal", "turn", "initiative_delivery", "call_followup")),
            Record.status.not_in(("deleted", "invalidated")), DATA["source_ids"].op("?|")(
                cast(sorted(affected), ARRAY(Text))))).all()
        affected = set()
        for row in rows:
            data = json.loads(row.payload)
            if row.kind == "turn" and (data.get("model_route") or {}).get("provider") not in ("initiative", "reminder_due"):
                continue
            if row.kind == "autonomy_candidate" and data.get("origin") != "chat_reflection":
                continue
            if row.kind == "goal" and not any(
                s.scalar(_records("chat_reflection", Record.id == ref)) for ref in data.get("source_ids", [])
            ):
                continue
            _retire(row)
            affected.add(row.id)


def _limit_reason(s, prefs, current, *, reserve=0):
    if not prefs["daily_limit"]:
        return "daily"
    if not prefs["weekly_limit"]:
        return "weekly"
    if prefs["contact_mode"] == "adaptive":
        from .contact_rhythm import pause
        return pause(s, current)
    today = current.astimezone(ZONE).date()
    monday = today - timedelta(days=today.weekday())
    start = datetime.combine(monday, time.min, ZONE).astimezone(timezone.utc)
    rows = s.scalars(_latest(_records("initiative_attempt", Record.created_at >= start.isoformat()))).all()
    if len(rows) + reserve >= prefs["weekly_limit"]:
        return "weekly"
    today_count = sum(_instant(row.created_at).astimezone(ZONE).date() == today for row in rows)
    if today_count + reserve >= prefs["daily_limit"]:
        return "daily"
    return None


def contact_status(db):
    """Report settings and current pauses without reserving a message or saving excerpts."""
    current = _clock()
    with db.sessions() as s:
        prefs = _prefs(s)
        return prefs, _pause_reason(prefs, current, s) or _limit_reason(s, prefs, current)


def _can_follow_up(s, current, last_owner):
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


def pauses_call_followup(text):
    phrase = text.strip().rstrip("。！？!?")
    return bool(CALL_PAUSE.fullmatch(phrase) or OPT_OUT.fullmatch(phrase))


def _call_followups_enabled(prefs, current):
    snooze = _instant(prefs.get("snoozed_until"))
    return prefs["reflection_enabled"] and (snooze is None or current >= snooze)


def _live_call_followup(s, data, current):
    suppressed = _suppressed(s)
    return (_call_followups_enabled(_prefs(s), current)
            and _live_refs(s, data["source_ids"], suppressed)
            and eligible_owner_statement(s, s.get(Record, data["source_turn_id"]), suppressed, allow_audio=True)
            and all(s.get(Record, ref).revision == revision for ref, revision in data["revisions"].items()))


def reserve_call_followup(db, session_id, now=None):
    """Choose one grounded question for an open call. Delivery is recorded after audio playback."""
    current = _clock(now)
    with db.tx() as s:
        if not _call_followups_enabled(_prefs(s), current):
            return None
        suppressed = _suppressed(s)
        recent = s.scalars(_owner_turns(session_id).where(
            Record.created_at >= (current - timedelta(days=14)).isoformat()).limit(24)).all()
        statements = [(row, eligible_owner_statement(s, row, suppressed, allow_audio=True)) for row in recent]
        # A sensitive last exchange pauses spontaneous contact, even if an older source is usable.
        if statements and not statements[0][1]:
            return None
        records = s.scalars(_records("call_followup", DATA["session_id"].astext == session_id,
            Record.created_at >= (current - timedelta(days=14)).isoformat())).all()
        used_sources = {json.loads(row.payload)["source_turn_id"] for row in records
                        if row.status in ("heard", "answered") or (
                            row.status == "playing" and current - _instant(row.created_at) < timedelta(minutes=4))}
        observations = s.scalars(_latest(_records("chat_reflection", Record.status == "active",
            DATA["session_id"].astext == session_id, DATA["material_id"].astext.is_not(None))).limit(16)).all()
        for index, (source, data) in enumerate(statements):
            if not data or source.id in used_sources or not _unused(s, "open_loop:" + source.id):
                continue
            words = data["text"].strip().rstrip("。！!？?")
            if not 1 < len(words) <= 95 or words.endswith(("吗", "嗎", "么", "麼")) or pauses_call_followup(words):
                continue
            observation = next((row for row in observations if json.loads(row.payload)["source_turn_id"] == source.id
                                and _reflection_live(s, row, suppressed)), None)
            refs = [source.id, data["evidence_id"]]
            if observation:
                notes = json.loads(observation.payload)
                label = notes.get("study_topic") or words
                excerpt = re.split(r"[。！？!?；;]", notes["observation"].split("「", 1)[-1])[0].rstrip("」")
                if not safe_topic_query(excerpt, 60):
                    continue
                message = f"上次聊到「{label}」，我在资料里看到「{excerpt}」，你想先试试这一步吗？"
                refs.extend([observation.id, notes["candidate_id"], *notes["source_ids"]])
            elif STUDY.search(words):
                question = "你最想先弄懂哪一部分？"
            elif OPEN_LOOP.search(words):
                question = "这件事后来进展怎么样？"
            elif CALL_EXPERIENCE.search(words):
                question = "回头想想，哪一段最让你印象深？"
            else:
                continue
            if any(prior and CALL_PROGRESS.search(prior["text"]) and len(tokens(prior["text"]) & tokens(words)) >= 2
                   for _, prior in statements[:index]):
                continue
            if not observation:
                plan = CALL_PLAN_DETAIL.match(words)
                if plan and question == "这件事后来进展怎么样？":
                    message = f"你之前提过要{plan[1]}，后来有进展吗？"
                elif plan:
                    message = f"你之前提过想{plan[1]}，{question}"
                else:
                    detail = re.split(r"[，。；！？,;!?]", words, maxsplit=1)[0][:50]
                    message = f"我还在想你说的「{detail}」，{question}"
            if s.get(Record, session_id):
                refs.append(session_id)
            revisions = {ref: s.get(Record, ref).revision for ref in refs}
            result = db.add(s, "owner", "call_followup", {
                "session_id": session_id, "source_turn_id": source.id, "source_ids": list(revisions),
                "revisions": revisions, "topic": words, "question": message,
            }, "playing")
            return view(result)
        return None


def call_followup_playable(db, item_id):
    with db.sessions() as s:
        row = s.get(Record, item_id)
        return bool(row and row.status == "playing" and _live_call_followup(s, json.loads(row.payload), _clock()))


def finish_call_followup(db, item_id, played):
    with db.tx() as s:
        row = s.get(Record, item_id)
        if not row or row.status != "playing":
            return False
        data = json.loads(row.payload)
        heard = bool(played and _live_call_followup(s, data, _clock()))
        row.status = "heard" if heard else "interrupted"
        row.revision += 1
        key = "open_loop:" + data["source_turn_id"]
        if heard and _unused(s, key):
            db.add(s, "owner", "initiative_attempt", {"key": key})
        return heard


def call_followup_context(db, item_id, session_id):
    with db.sessions() as s:
        row = s.get(Record, item_id)
        if not row or row.status != "heard":
            return None
        data = json.loads(row.payload)
        if data["session_id"] != session_id or not _live_call_followup(s, data, _clock()):
            return None
        return {"kind": "call_followup", "question": data["question"]}, data["revisions"]


def record_call_followup_answer(db, item_id, turn_id):
    with db.tx() as s:
        row, turn = s.get(Record, item_id), s.get(Record, turn_id)
        if not row or row.status != "heard":
            return
        data = json.loads(row.payload)
        answer = eligible_owner_statement(s, turn, _suppressed(s), allow_audio=True)
        if (not answer or (answer.get("session_id") or "legacy") != data["session_id"]
                or not _live_call_followup(s, data, _clock()) or pauses_call_followup(answer["text"])):
            return
        words = answer["text"]
        if len(tokens(words) & tokens(data["topic"])) < 2 and not CALL_SHORT_ANSWER.fullmatch(words.strip()):
            return
        refs = list(dict.fromkeys([*data["source_ids"], turn_id, answer["evidence_id"]]))
        data.update(source_ids=refs, answer_turn_id=turn_id)
        row.payload = json.dumps(data, ensure_ascii=False)
        row.status = "answered"
        row.revision += 1
        db.add(s, "owner", "chat_reflection", {
            "source_turn_id": turn_id, "source_ids": refs, "session_id": data["session_id"],
            "category": "experience", "call_topic": data["topic"],
        }, "pending")


def _life_share(s, current, owner, suppressed, prefs):
    """Optional conversation starters never compete with a pending follow-up."""
    last = _instant(owner.created_at)
    if not timedelta(minutes=30) <= current - last < timedelta(days=3):
        return None
    if not prefs["share_experiences"]:
        return None
    adaptive = prefs["contact_mode"] == "adaptive"
    if not adaptive:
        midnight = datetime.combine(current.astimezone(ZONE).date(), time.min, ZONE).astimezone(timezone.utc)
        for attempt in s.scalars(_latest(_records("initiative_attempt",
                                    Record.created_at >= min(last, midnight).isoformat()))):
            stamp = _instant(attempt.created_at)
            if stamp >= last or (stamp >= midnight and json.loads(attempt.payload)["key"].startswith("life_share:")):
                return None
    if current - last < timedelta(hours=2) and s.scalar(_records(
            "chat_reflection", DATA["source_turn_id"].astext == owner.id,
            Record.status.in_(("pending", "active"))).limit(1)):
        return None
    from .home_sharing import suggest

    return suggest(s, current, suppressed, adaptive=adaptive)


def _followup_text(data):
    words = data["quote"]
    if (not data.get("material_id") and "知识库" in words
            and re.search(r"整理|搭建|构思|规划|建立", words)):
        return ("上次你提到要整理知识库。我想先挑一个你经常要查的问题，"
                "用三份资料试试能不能找回答案、定位到原文，再决定怎么分类。你最想先查什么？")
    reading = (" " + data["observation"] + "。") if data.get("material_id") else ""
    return f"上次你说「{words}」。{reading}{data['question']}"


def _plan_followup(data, source, today):
    """Do not ask how a future plan went before its calendar day in Shanghai."""
    if data.get("material_id"):
        return _followup_text(data)
    plan = re.search(r"我(明天|后天|下周)(?:准备|打算|要|会)?([^，,。！!？?]{2,40})", data["quote"])
    if not plan:
        return _followup_text(data)
    start = _instant(source.created_at).astimezone(ZONE).date()
    offset = {"明天": 1, "后天": 2, "下周": 7 - start.weekday()}[plan[1]]
    if today < start + timedelta(days=offset):
        return None
    if "知识库" in plan[2]:
        return _followup_text(data)
    return f"还记得你说过「{plan[2]}」。这件事现在怎么样？想聊聊的话，我在。"


def _suggestion(s, current, last_owner, suppressed, prefs):
    from . import todo_planning

    owner_data = json.loads(last_owner.payload)
    if owner_data.get("reminder"):
        # A private task receipt must never unlock unrelated contact or reflection.
        return todo_planning.suggest(s, current, last_owner, suppressed)
    sid = owner_data.get("session_id") or "legacy"
    today = current.astimezone(ZONE).date()
    # Home requests never include the observed screen, filenames or supplied credentials.
    from . import home_requests
    for issue in s.scalars(home_requests._requests().where(Record.status == "active")):
        item = json.loads(issue.payload)
        notice = item.get("notice", 0)
        key = "home_help:" + issue.id + (f":{notice}" if notice else "")
        if issue.id not in suppressed and home_requests.pending(s, issue, current) and _unused(s, key):
            from .home_policy import help_text
            return last_owner, dict(key=key, trigger="home_help", source_id=issue.id,
                                    reason="家里的活动需要你协助。",
                                    reply=help_text(item["activity"], item.get("code")), refs=[issue.id],
                                    help_notice=notice)
    cards = _latest(_records("card", Record.status == "active", DATA["subtype"].astext == "anniversary")).limit(64)
    for card in s.scalars(cards):
        data = json.loads(card.payload)
        # New calendar cards have a dedicated delivery. Preserve legacy greetings only.
        if "repeat_yearly" in data:
            continue
        stamp = _instant(data.get("remind_at"))
        title = data.get("title")
        local_date = stamp.astimezone(ZONE) if stamp else None
        if (not local_date or local_date.date() > today or local_date.month != today.month
                or local_date.day != today.day or local_date.time() > current.astimezone(ZONE).time() or _private(data)
                or not safe_topic_query(title) or not _live_refs(s, [card.id], suppressed)):
            continue
        topic = data.get("session_id") or sid
        source = s.scalar(_chat_turns(topic).limit(1))
        key = f"anniversary:{card.id}:{today}"
        if source and eligible_owner_statement(s, source, suppressed) and _unused(s, key):
            return source, dict(key=key, trigger="anniversary", source_id=card.id, reason="你设的纪念日是今天。",
                                reply=f"今天是你记下的「{title}」。想聊聊这个日子吗？", refs=[card.id])
    if prefs["contact_mode"] == "adaptive":
        if plan := todo_planning.suggest(s, current, last_owner, suppressed):
            return plan
    query = _latest(_records("chat_reflection", Record.status == "active",
                    DATA["category"].astext.is_distinct_from("experience"),
                    DATA["reflected_at"].astext >= (current - timedelta(days=7)).isoformat())).limit(24)
    if prefs["reflection_enabled"]:
        for reflection in s.scalars(query):
            data = json.loads(reflection.payload)
            source = s.get(Record, data["source_turn_id"])
            if not source or not timedelta(hours=2) <= current - _instant(source.created_at) <= timedelta(days=7):
                continue
            key = "open_loop:" + source.id
            latest = s.scalar(_chat_turns(data["session_id"]).limit(1))
            if latest != source or not _unused(s, key) or not _reflection_live(s, reflection, suppressed, for_chat=True):
                continue
            if data.get("study_topic"):
                return source, dict(key=key, trigger="open_loop", source_id=source.id,
                                    reason="后台已核对这次聊天交代的学习主题。",
                                    reply=f"你让我学的「{data['study_topic']}」，我查过本机资料了。{data['observation']}",
                                    refs=[reflection.id, *data["source_ids"]])
            reply = (_plan_followup(data, source, today) if prefs["contact_mode"] == "adaptive"
                     else _followup_text(data))
            if not reply:
                continue
            return source, dict(key=key, trigger="open_loop", source_id=source.id,
                                reason="你在这次聊天里提到还有想继续的事。",
                                reply=reply,
                                refs=[reflection.id, *data["source_ids"]])
    story = _life_share(s, current, last_owner, suppressed, prefs)
    if story:
        return last_owner, story
    # The 30-day decay constant and 5-event prior follow the relationship view.
    # New conversations reduce the expected interval; elapsed time uses the real clock.
    age = current - _instant(last_owner.created_at)
    if not timedelta(days=3) <= age <= timedelta(days=90):
        return None
    history = s.scalars(_chat_turns().limit(64))
    weight = sum(math.exp(-max(0, (current - _instant(row.created_at)).days) / 30)
                 for row in history if eligible_owner_statement(s, row, suppressed))
    closeness = weight / (weight + 5)
    key = "relationship_gap:" + last_owner.id
    if age >= timedelta(days=30 * (1 - closeness)) and _unused(s, key):
        return last_owner, dict(key=key, trigger="relationship_gap", source_id=last_owner.id,
                                reason=f"距离我们上次聊天已经有 {age.days} 天了。",
                                reply=f"距离上次聊天有 {age.days} 天了。最近过得怎么样？", refs=[])
    return None


def publish_due(db, now=None, voice=None, background=None):
    from .briefings import ForecastRequest

    if background and background.ready:
        return _publish_due(db, _clock(now), voice, weather=background.take())
    result = _publish_due(db, _clock(now), voice)
    if isinstance(result, ForecastRequest):
        # Never hold the owner lock or a database session during weather I/O.
        # Re-evaluate contact rules, subscription, local date and deduplication.
        if background:
            background.start(result)
            return None
        forecast = result.fetch()
        return _publish_due(db, _clock(now), voice, weather=(result, forecast))
    return result


def _publish_due(db, current, voice, *, weather=None):
    from . import briefings

    with db.tx() as s:
        prefs = _prefs(s)
        pause = (_pause_reason(prefs, current, s) or ("busy" if _occupied(s, current) else None)
                 or _limit_reason(s, prefs, current))
        adaptive = prefs["contact_mode"] == "adaptive"
        proposal = briefings.due(s, current, weather=weather, db=db, pause=pause, prefs=prefs)
        if isinstance(proposal, briefings.ForecastRequest):
            return proposal
        if proposal is briefings.BLOCKED:
            return None
        if not proposal:
            if pause or weather is not None:
                return None
            owner = s.scalar(_chat_turns().limit(1))
            suppressed = _suppressed(s)
            if not eligible_owner_statement(s, owner, suppressed, allow_todo=adaptive):
                return None
            if not adaptive and not _can_follow_up(s, current, owner):
                return None
            proposal = _suggestion(s, current, owner, suppressed, prefs)
            if not proposal or adaptive and voice and not voice.consider(s, current, owner, proposal[1]):
                return None
        origin, item = proposal
        data = json.loads(origin.payload)
        sid = data.get("session_id") or "legacy"
        source_ids = list(dict.fromkeys([origin.id, data["evidence_id"], *item["refs"]]))
        route = dict(provider="initiative", trigger=item["trigger"], source_turn_id=origin.id,
                     source_id=item["source_id"], reason=item["reason"])
        if item.get("help_notice"):
            route["help_notice"] = item["help_notice"]
        if item.get("weather_receipt"):
            route["weather_receipt"] = item["weather_receipt"]
        payload = dict(text="", reply=item["reply"], session_id=sid,
                       hidden_roles=["user"], routing="local_only", generation=1,
                       source_ids=source_ids, model_route=route, finished_at=current.isoformat())
        ledger = {"key": item["key"]}
        if item["trigger"] == "news_brief":
            from . import dynamic_cards

            dynamic_cards.attach(s, payload)
        if "todo_revisions" in item:
            payload["todo_revisions"] = item["todo_revisions"]
            if "reminder" in item:
                payload["reminder"] = {**item["reminder"], "text": item["reply"]}
                ledger["todo_ids"] = list(item["todo_revisions"])
        turn = db.add(s, "owner", "turn", payload, "completed")
        turn.created_at = current.isoformat()
        # Keep a content-free dispatch ledger when a message is hidden or evidence is erased.
        attempt = db.add(s, "owner", "initiative_attempt", ledger)
        attempt.created_at = current.isoformat()
        # A late conversation permits an in-app message only. Never queue it
        # for an audible push that could arrive after the window ends.
        if not _quiet_window(prefs, current):
            delivery = db.add(s, "owner", "initiative_delivery", {"turn_id":turn.id,
                              "session_id":sid, "source_ids":[turn.id]}, "queued")
            delivery.created_at = current.isoformat()
        db.emit(s, "owner", "initiative.created", {"turn_id":turn.id, "session_id":sid, "source_turn_id":origin.id})
        db.emit(s, "owner", "turn.completed", {"turn_id":turn.id, "action_executed":False})
        return turn.id


def _visible_contact(s, row, *, now=None):
    if not row or row.scope != "owner" or row.kind != "turn" or row.status != "completed":
        return None
    data = json.loads(row.payload)
    route = data.get("model_route") or {}
    suppressed = _suppressed(s)
    if (route.get("provider") != "initiative" or "assistant" in data.get("hidden_roles", [])
            or not _live_refs(s, data.get("source_ids"), suppressed, for_chat=True)
            or not eligible_owner_statement(s, s.get(Record, route["source_turn_id"]), suppressed,
                                            allow_todo=route.get("trigger") in ("todo_plan", "todo_followup"),
                                            allow_brief=route.get("trigger") == "news_brief")):
        return None
    if route.get("trigger") == "news_brief":
        from . import briefings

        if not briefings.live(s, data, _clock(now)):
            return None
    if route.get("trigger") == "life_share":
        from .home_sharing import live
        if not _prefs(s)["share_experiences"] or not live(s, data, suppressed):
            return None
    for ref in data["source_ids"]:
        source = s.get(Record, ref)
        if source.kind in ("home_help", "home_request"):
            from .home_requests import pending
            if (not pending(s, source)
                    or route.get("help_notice", 0) != json.loads(source.payload).get("notice", 0)):
                return None
        if source.kind == "chat_reflection" and not _reflection_live(s, source, suppressed, for_chat=True):
            return None
    return dict(turn_id=row.id, session_id=data["session_id"], created_at=row.created_at,
                trigger=route["trigger"], source_id=route["source_id"], source_turn_id=route["source_turn_id"],
                reason=route["reason"], message=data["reply"])


def deliverable(s, turn_id, *, now=None):
    current = _clock(now)
    row = s.get(Record, turn_id)
    if _pause_reason(_prefs(s), current, s, allow_chat=False) or not _visible_contact(s, row, now=current):
        return False
    if not timedelta(0) <= current - _instant(row.created_at) <= DELIVERY_WINDOW:
        return False
    if _occupied(s, current):
        return False
    data = json.loads(row.payload)
    if data.get("todo_revisions"):
        if _prefs(s)["contact_mode"] != "adaptive":
            return False
        for card_id, revision in data["todo_revisions"].items():
            card = s.get(Record, card_id)
            if not card or card.status != "active" or card.revision != revision:
                return False
    latest = s.scalar(_owner_turns().limit(1))
    return bool(latest and _instant(latest.created_at) <= _instant(row.created_at))


def today_summary(db):
    """Describe only visible in-app contacts. A dispatch attempt is not a delivery receipt."""
    current = _clock()
    today = current.astimezone(ZONE).date()
    start = datetime.combine(today, time.min, ZONE).astimezone(timezone.utc)
    names = {"news_brief": "每日简报", "home_help": "居家求助", "anniversary": "纪念日", "open_loop": "话题跟进",
             "relationship_gap": "近况问候", "life_share": "生活分享",
             "todo_plan": "待办规划", "todo_followup": "待办跟进"}
    with db.sessions() as s:
        rows = _latest(_records("turn", Record.status == "completed",
                                DATA["model_route"]["provider"].astext == "initiative",
                                Record.created_at >= start.isoformat(), Record.created_at <= current.isoformat()))
        labels = [names.get(item["trigger"], "留言") for row in s.scalars(rows)
                  if (item := _visible_contact(s, row))]
    if not labels:
        return "今天的聊天记录里没有仍可见的主动留言。"
    return f"今天的聊天里能看到我主动发的 {len(labels)} 条消息，涉及{'、'.join(dict.fromkeys(labels))}。我无法据此确认锁屏推送是否送达。"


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
