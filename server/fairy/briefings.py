"""Explicit owner subscriptions. Public feeds never receive the selected topic."""
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, timedelta
import hashlib
import json
import re

import httpx
from sqlalchemy import func, select, tuple_

from . import brief_intent as intent, capability_center, initiative, outlook
from .service import Service
from .store import Record
from .weather import CityForecasts


_READ = re.compile(r"(?:请)?(?:给我|帮我整理|看看|查看)?(?:一份)?(?:今天的?|最近的?)?" + intent.TOPIC + "简报")
_ROUTE = {"provider": "home", "cloud_used": False, "brief_request": True}
_CITY_NOTE = "按你确认的城市查询，不会后台定位。"
_CANCEL = "发「取消每日简报」可关闭。"


def matches(words):
    return bool(_READ.fullmatch(words) or intent.intent(words))


def _daily(words, *, stored=False):
    plan = intent.request(words, stored=stored)
    if plan and plan.minute is not None and not plan.confirm:
        return plan.minute, plan.topic


def relevant(item, topic):
    return (topic == "新闻" or item["topic"] == topic or (topic == "财经" and item["topic"] == "经济")
            or (topic in ("国际", "全球") and item["section"] == "world")
            or (topic == "国内" and item["section"] == "domestic"))


def _articles(s, at, topic, *, daily=False, balanced=False):
    info = outlook._state(s, at)
    rows = []
    for item in sorted(info["articles"], key=lambda a: a["published_at"], reverse=True):
        if daily and (at - datetime.fromisoformat(item["published_at"])).total_seconds() >= 86400:
            continue
        if relevant(item, topic):
            rows.append(item)
    if balanced:
        # Avoid crowding out the other section when the newest stories are all domestic.
        domestic = [r for r in rows if r["section"] == "domestic"]
        world = [r for r in rows if r["section"] == "world"]
        rows = [group[i] for i in range(5) for group in (domestic, world) if i < len(group)]
    return rows[:5], info["status"]


def _render(topic, rows, *, weather=None):
    heading = f"{topic}简报 · {len(rows)} 条报道标题，尚未独立核实。"
    sections = {"domestic": "国内", "world": "国际"}
    if weather:
        for section, label in sections.items():
            if not any(item["section"] == section for item in rows):
                heading += f"{label}暂无近 24 小时内的报道。"
        heading += "\n" + weather
    lines = [heading]
    for item in rows:
        date = item["published_at"][:16].replace("T", " ")
        label = f'{sections[item["section"]]} · ' if weather else ""
        lines.append(f'{item["title"]}\n{date} · {item["source"]} · {label}{item["topic"]}\n{item["url"]}')
    return "\n\n".join(lines)


def _visible(s, refs, suppressed):
    if not initiative._live_refs(s, refs, suppressed, for_chat=True):
        return False
    return all(Service(None).turn_source_visible(s, s.get(Record, ref)) for ref in refs)


def _receipt(turn_id, source, refs, schedule):
    # Bind even short approvals/edits to their source chain and exact accepted
    # schedule. The comparison copy lives separately from the chat metadata.
    fields = [turn_id, source.get("session_id"), source["evidence_id"], source["text"], refs, schedule]
    return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()


def _accepted(schedule, city):
    return dict(schedule, city=city) if city else schedule


def _subscription(s, data):
    rid = data.get("brief_turn")
    if not rid or not data.get("news_enabled"):
        return
    origin = s.get(Record, rid)
    suppressed = initiative._suppressed(s)
    request = initiative.eligible_owner_statement(s, origin, suppressed, allow_brief=True)
    if not request or not _visible(s, request["source_ids"], suppressed):
        return
    route = request.get("model_route", {})
    if not route.get("daily_brief"):
        return
    # Earlier releases kept the full command in the subscribing turn. The last
    # owner statement in a multi-turn request may contain only "确认".
    if "brief_schedule" not in route and "brief_receipt" not in data and "brief_city" not in data:
        if schedule := _daily(request["text"], stored=True):
            return origin, *schedule, None
        return
    schedule = route.get("brief_schedule")
    city = data.get("brief_city")
    if (not isinstance(schedule, dict) or bool(schedule.get("weather")) != bool(city)
            or city and (not isinstance(city, str) or intent.city_name(city) != city)
            or data.get("brief_receipt") != _receipt(origin.id, request, request["source_ids"], _accepted(schedule, city))):
        return
    topic, minute, start = schedule.get("topic"), schedule.get("minute"), schedule.get("start")
    if topic not in intent.TOPICS or type(minute) is not int or not 0 <= minute < 1440:
        return
    if start is not None:
        try:
            date.fromisoformat(start)
        except (TypeError, ValueError):
            return
    if original := intent.request(request["text"]):
        if (minute, topic, start) != (original.minute, original.topic, _start(origin.created_at, original.tomorrow)):
            return
    return origin, minute, topic, start


def _start(created_at, tomorrow):
    if tomorrow:
        day = datetime.fromisoformat(created_at).astimezone(initiative.ZONE).date()
        return (day + timedelta(days=1)).isoformat()


def _description(topic, minute, start, city=None):
    if city:
        topic = f"国内和国际要闻与{city}气温"
    first = f"从 {start} 起，" if start else ""
    return f"{first}每天北京时间 {minute // 60:02}:{minute % 60:02} 的{topic}简报"


def _draft(route, plan, start, data):
    route["brief_draft"] = dict(asdict(plan), start=start, revision=data.get("revision", 0),
                                replacing=data.get("brief_turn"))
    if plan.minute is None:
        return f"每天{plan.period}几点发{plan.topic}简报？请告诉我北京时间。本次未设置。"
    change = "这会替换原订阅。" if data.get("brief_turn") else ""
    return f"要订阅{_description(plan.topic, plan.minute, start)}吗？{change}回复「确认」订阅。本次未设置。"


def propose(service, turn, topic, minute, *, snapshot, read_now=False):
    """Model selections are drafts. They cannot authorize subscription or cancellation."""
    if (topic not in intent.TOPICS or type(minute) is not int or not 0 <= minute < 1440
            or turn.get("owner_chat") is not True or turn.get("call_only") or turn.get("media_ref")
            or turn.get("media_type", "text") != "text" or not intent.may_propose(turn["text"], topic, minute)):
        return
    route = dict(_ROUTE, semantic_plan=True)
    start = _start(turn["created_at"], "从明天" in turn["text"])
    with service.db.sessions() as s:
        reply = _draft(route, intent.Plan(topic, minute, confirm=True), start, outlook._data(outlook._row(s)))
    return service.finish_turn(turn["id"], text=reply, metadata=route, snapshot=snapshot,
                               brief_read=topic if read_now else None)


def _prior(s, sid, created_at, turn_id, *, through_location=False, through_review=False):
    # Only an explicit weather continuation may bridge phone permission checks.
    # Never skip a hidden, failed or unrelated turn to revive an old proposal.
    query = select(Record).where(
        Record.scope == "owner", Record.kind == "turn", Record.status != "call_summary",
        func.coalesce(initiative.DATA["session_id"].astext, "legacy") == sid,
        tuple_(Record.created_at, Record.id) < (created_at, turn_id),
    ).order_by(Record.created_at.desc(), Record.id.desc()).limit(12 if through_review else 4 if through_location else 1)
    reviewed = None
    for index, previous in enumerate(s.scalars(query)):
        payload = json.loads(previous.payload)
        if previous.status != "completed" or payload.get("hidden_roles"):
            return
        route = payload.get("model_route") or {}
        if route.get("draft_cancelled"):
            return
        if route.get("brief_request") and (
                route.get("brief_draft") or route.get("weather_draft") or route.get("daily_brief") or route.get("brief_status")):
            if reviewed and (reviewed != previous.id or not route.get("weather_draft")):
                return
            return previous, route
        if payload.get("owner_chat") is not True or payload.get("call_only") or initiative._private(payload):
            return
        if through_review and (not through_location or reviewed or route.get("review_task_id")):
            # A review is never an approval. Every intervening read must cite
            # the very same, still-visible draft in this topic.
            target = route.get("review_task_id")
            refs = payload.get("source_ids", [])
            suppressed = initiative._suppressed(s)
            if (route.get("provider") != "capabilities" or route.get("review_level") not in ("verify", "recheck")
                    or not target or target not in refs or reviewed and reviewed != target
                    or route.get("location_result") or not initiative.eligible_owner_statement(s, previous, suppressed)
                    or not _visible(s, refs, suppressed)):
                return
            reviewed = target
            continue
        if not through_location or index >= 3:
            return
        # A chain of location checks cannot be mixed with a chain of reviews.
        through_review = False
        from .device_location import asks_current_position, asks_location_status

        words = payload.get("text", "")
        if route.get("provider") in ("iphone_location", "open-meteo", "weatherkit") and intent.weather_command(intent.normalize(words)):
            # V17 could route an entire request to an ordinary weather lookup.
            return previous, route
        if (route.get("provider") not in ("iphone_location", "capabilities")
                or not (asks_current_position(words) or asks_location_status(words))
                or not _visible(s, [previous.id, *payload["source_ids"]], initiative._suppressed(s))):
            return


def continuation(service, turn, words):
    """Fast preview only. The owner transaction rechecks scope, permission and lineage."""
    action = intent.reply(words)
    if not action:
        return False
    with service.db.sessions() as s:
        prior = _prior(s, turn.get("session_id") or "legacy", turn["created_at"], turn["id"])
        return bool(prior and (prior[1].get("brief_draft") or action in ("edit", "decline")))


class _ReceiptMismatch(Exception):
    pass


def _save(db, s, row, data, turn_id, receipt=None, city=None):
    data.pop("brief_block", None)
    if city:
        data["brief_city"] = city
    else:
        data.pop("brief_city", None)
    if turn_id:
        data.update(brief_turn=turn_id, brief_receipt=receipt)
    else:
        data.pop("brief_turn", None)
        data.pop("brief_receipt", None)
    try:
        with s.begin_nested():
            outlook._save(db, s, row, data)
            s.flush()
            s.refresh(row, attribute_names=["payload"])
            saved = outlook._data(row)
            if (saved.get("brief_turn") != turn_id or saved.get("brief_receipt") != receipt
                    or saved.get("brief_city") != city):
                raise _ReceiptMismatch
    except _ReceiptMismatch:
        return False
    return True


def _followup(s, turn, source, data, words, refs, route):
    """Resolve a reply without turning an unconfirmed model suggestion into a command."""
    sid = source.get("session_id") or "legacy"
    prior = _prior(s, sid, turn.created_at, turn.id)
    action = intent.reply(words)
    if not action or (not prior and intent.intent(words) != "edit"):
        return
    old, meta = prior or (None, {})
    if draft := meta.get("brief_draft"):
        suppressed = initiative._suppressed(s)
        payload = initiative.eligible_owner_statement(s, old, suppressed, allow_brief=True)
        if not payload:
            return
        # A semantic draft is bound only to exact spans from that owner turn.
        # Unrelated model history/config was validated when the suggestion was made.
        prior_refs = [payload["evidence_id"]] if meta.get("semantic_plan") else payload["source_ids"]
        if not _visible(s, prior_refs, suppressed):
            return
        if action == "decline":
            return "已取消本次简报建议，原有订阅不变。"
        if draft["revision"] != data.get("revision", 0) or draft["replacing"] != data.get("brief_turn"):
            return "新闻权限或原订阅已变化，本次未设置。请重新发起订阅。"
        plan = intent.Plan(draft["topic"], draft["minute"], draft["period"], confirm=draft["confirm"])
        start = draft["start"]
    else:
        active = _subscription(s, data)
        if not active or (old and active[0].id != meta.get("brief_status", old.id)):
            return
        origin, minute, topic, start = active
        payload = json.loads(origin.payload)
        if sid != (payload.get("session_id") or "legacy"):
            return
        if action == "decline":
            return "cancel"
        if action != "edit":
            return
        old = origin
        prior_refs = payload["source_ids"]
        plan = intent.Plan(topic, minute)
    refs.extend([old.id, *prior_refs])
    if action in ("edit", "time"):
        minute = intent.revised_time(words, plan.period)
        if minute is None:
            if draft:
                return _draft(route, replace(plan, minute=None), start, data)
            return
        plan = replace(plan, minute=minute)
        if plan.confirm:
            return _draft(route, plan, start, data)
    if plan.minute is None:
        return _draft(route, plan, start, data)
    return plan, start


def handle(db, s, turn, words, route, *, references=None):
    """Run under finish_turn's owner lock, atomically with the receipt."""
    from . import v18_brief

    route["brief_request"] = True
    if read := _READ.fullmatch(words):
        rows, status = _articles(s, outlook._now(), read[1])
        return _render(read[1], rows) if rows else f"暂无符合条件的{read[1]}简报。{status}"
    kind = intent.intent(words)
    row = outlook._row(s)
    data = outlook._data(row)
    if kind == "inquiry":
        block = capability_center.news_block(s, data)
        return f"每日简报按北京时间安排。{block}这次未设置或修改订阅。"
    if kind == "status":
        active = _subscription(s, data)
        if not active:
            return "未设置每日简报。"
        origin, minute, topic, start = active
        route["brief_status"] = origin.id
        sid = json.loads(origin.payload).get("session_id") or "legacy"
        same = sid == (json.loads(turn.payload).get("session_id") or "legacy")
        city = data.get("brief_city")
        if city:
            v18_brief.task(route, "completed", "按已保存的城市查询预报")
            if not same:
                return "已在其他话题设置新闻与气温简报。请回到原话题查看城市或修改订阅。"
        detail = _progress(s, outlook._now(), data, active, dated=False)["detail"] if same else "回原话题查看本期进度。"
        return _description(topic, minute, start, city) + "。" + (_CITY_NOTE if city else "") + detail + _CANCEL
    source = json.loads(turn.payload)
    refs = references if references is not None else source["source_ids"]
    schedule = city = None
    if route.get("resume_checkpoint"):
        from . import continuity
        return continuity.resume(s, turn, source, route, refs, data)
    if "_weather_input" in route:
        result = v18_brief.resolve(s, turn, source, words, route, refs, data)
        if isinstance(result, str):
            return result
        plan, start, city = result
        schedule = plan, start
    elif kind == "schedule":
        plan = intent.request(words)
        start = _start(turn.created_at, plan.tomorrow)
        if plan.minute is None or plan.confirm:
            return _draft(route, plan, start, data)
        schedule = plan, start
    elif kind != "cancel":
        schedule = _followup(s, turn, source, data, words, refs, route)
        if isinstance(schedule, str) and schedule != "cancel":
            return schedule
        if schedule and data.get("brief_turn") in refs:
            city = data.get("brief_city")
    if kind == "cancel" or schedule == "cancel":
        combined = data.get("brief_city")
        if data.get("brief_turn") and not _save(db, s, row, data, None):
            return "无法核实取消结果，原有简报订阅不变。"
        route["brief_cancelled"] = True
        if combined:
            v18_brief.task(route, "cancelled", "已关闭简报并移除订阅城市")
        return "已取消每日简报。"
    if not schedule:
        route["brief_unparsed"] = True
        return "本次未设置。你想看什么主题的简报，每天北京时间几点发？"
    if reason := capability_center.news_block(s, data):
        return reason + "未设置每日简报。"
    sid = source.get("session_id") or "legacy"
    session = s.get(Record, sid)
    if (initiative._private(source) or (session and initiative._private(json.loads(session.payload)))
            or not _visible(s, refs, initiative._suppressed(s))):
        return "当前话题不允许主动联系，未设置每日简报。"
    plan, start = schedule
    confirmed = dict(topic=plan.topic, minute=plan.minute, start=start)
    if city:
        confirmed["weather"] = True
        if route.pop("_apple_weather", False):
            confirmed["apple_weather"] = True
    replacing = bool(data.get("brief_turn"))
    receipt = _receipt(turn.id, source, refs, _accepted(confirmed, city))
    if not _save(db, s, row, data, turn.id, receipt, city):
        if city:
            v18_brief.task(route, "blocked", "重新核对订阅")
        return "无法核实订阅结果，未设置每日简报。"
    route["daily_brief"] = True
    route["brief_schedule"] = confirmed
    if city:
        v18_brief.task(route, "completed", "按已保存的城市查询预报并发送简报")
    change = "，替换之前的订阅" if replacing else ""
    local = datetime.fromisoformat(turn.created_at).astimezone(initiative.ZONE)
    scheduled = local.replace(hour=plan.minute // 60, minute=plan.minute % 60)
    if initiative._quiet_window(initiative._prefs(s), scheduled):
        change += "。约定时间在当前静默时段内，可能延后或错过"
    return (f"已设置{_description(plan.topic, plan.minute, start, city)}{change}。" + (_CITY_NOTE if city else "")
            + "约定后两小时内，空闲且有新内容时发到本话题，遵守静默和联系额度。" + _CANCEL)


def preferred_topic(s, data):
    if data.get("brief_turn") and initiative._prefs(s)["enabled"]:
        if active := _subscription(s, data):
            return active[2]


@dataclass(frozen=True)
class ForecastRequest:
    origin: str
    key: str
    city: str
    apple: bool = False

    def fetch(self):
        # Called by the worker between transactions. Do not retain a stale cache.
        try:
            return CityForecasts(apple=self.apple).fetch(self.city)
        except (httpx.HTTPError, OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
            return None

    def forecast(self, result, current):
        if result:
            try:
                answer = CityForecasts.format(self.city, "今天", *result, current=current)
                if answer:
                    # The ordinary chat source link contains geocoder coordinates.
                    from .weatherkit import MARK
                    return answer.splitlines()[0] + (MARK if MARK in answer else "（预报来源为 Open-Meteo）")
            except (ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError):
                pass


def _edition_digest(origin, rows, reply, finished_at):
    return hashlib.sha256(json.dumps([origin, rows, reply, finished_at], sort_keys=True).encode()).hexdigest()


BLOCKED = object()  # A pending commitment takes priority over idle conversation.
_WINDOW = timedelta(hours=2)
_REASONS = {
    "disabled": "主动联系未开启", "snoozed": "今天已暂停联系", "quiet": "静默时段",
    "resting": "休息中", "busy": "当前忙碌", "daily": "当日额度已用尽", "weekly": "本周额度已用尽",
    "cooldown": "联系间隔未到", "unanswered": "当天的主动消息还没有回复",
    "privacy": "隐私保护", "permission": "新闻来源或阅读权限不可用",
    "empty": "暂无符合条件的新报道", "missing": "报道和气温均不可用",
}


def _edition(active, current):
    origin, minute, _, start = active
    local = current.astimezone(initiative.ZONE)
    at = local.replace(hour=minute // 60, minute=minute % 60, second=0, microsecond=0)
    if local < at - timedelta(days=1) + _WINDOW:
        at -= timedelta(days=1)
    created = datetime.fromisoformat(origin.created_at)
    first = max(outlook._day(created), date.fromisoformat(start) if start else date.min)
    at = datetime.combine(max(at.date(), first), at.timetz())
    if created >= at + _WINDOW:
        at += timedelta(days=1)
    return at, f"news_brief:{at.date()}"


def fulfillment(s, current=None):
    """Owner view. Never trigger a lookup, reserve budget or expose a city or message."""
    data = outlook._data(outlook._row(s))
    if active := _subscription(s, data):
        return _progress(s, current or outlook._now(), data, active)


def _progress(s, current, data, active, *, dated=True):
    at, key = _edition(active, current)
    label = f"北京时间 {at:%m月%d日 %H:%M} · " if dated else ""

    def summary(state, detail, next_step):
        return dict(state=state, title="每日简报", detail=label + detail + "。", next_step=next_step)

    if current < at:
        return summary("scheduled", "已安排", "到点后核对权限与内容")
    attempt = s.scalar(initiative._records("initiative_attempt", initiative.DATA["key"].astext == key))
    if attempt:
        # Match the existing content-free ledger to the chat created in the same transaction.
        route = initiative.DATA["model_route"]
        turn = s.scalar(initiative._records("turn", Record.status == "completed",
                        Record.created_at == attempt.created_at, route["provider"].astext == "initiative",
                        route["trigger"].astext == "news_brief", route["source_turn_id"].astext == active[0].id))
        if not turn or "assistant" in json.loads(turn.payload).get("hidden_roles", []):
            return summary("blocked", "本期已有发送记录，当前消息无法核实", "不重复发送")
        delivery = s.scalar(initiative._records("initiative_delivery", initiative.DATA["turn_id"].astext == turn.id))
        attempts = json.loads(delivery.payload).get("attempts", {}) if delivery else {}
        accepted = any(a.get("result") == "sent" for a in attempts.values())
        push = "推送服务已受理，" if accepted else ""
        return summary("posted", f"已发到聊天，{push}手机送达未知", "可在原话题查看")
    block = data.get("brief_block", {})
    reason = _REASONS.get(block.get("reason")) if block.get("key") == key else None
    if current >= at + _WINDOW:
        suffix = f"，上次检查因{reason}暂停" if reason else ""
        return summary("missed", "已过发送时段，未发出" + suffix, "下期重新检查")
    step = f"在 {(at + _WINDOW):%H:%M} 前重新检查"
    return summary("blocked", f"上次检查因{reason}暂停", step) if reason else summary("pending", "待发送", step)


def _pause(s, current, origin, pause):
    if pause == "unanswered":
        # An unanswered conversation yesterday doesn't cancel today's explicit subscription.
        last = s.scalar(initiative._latest(initiative._records("initiative_attempt")).limit(1))
        if last and outlook._day(initiative._instant(last.created_at)) < outlook._day(current):
            pause = None
    if pause or initiative._quiet_window(initiative._prefs(s), current):
        return pause or "quiet"
    latest = s.scalar(initiative._chat_turns().limit(1))
    if latest and latest.id != origin.id:
        data = json.loads(latest.payload)
        suppressed = initiative._suppressed(s)
        if not isinstance(data.get("text"), str):
            return "privacy"
        words = re.sub(r"(?<=\d):(?=\d{2}(?!\d))", "时", data["text"])
        if (latest.id in suppressed or initiative._private(data) or not initiative._visible_statement(s, data, suppressed)
                or initiative.LOCAL_PRIVATE.search(words) or initiative.SENSITIVE.search(words)):
            return "privacy"


def _reserve(s, prefs, current, at):
    # Forecast a *single* optional contact. No attempt is booked or quota bypassed.
    if prefs["contact_mode"] == "adaptive":
        from .contact_rhythm import DEFAULT_DELAY

        return at - current <= timedelta(minutes=DEFAULT_DELAY)
    return (at.date() == current.astimezone(initiative.ZONE).date()
            and initiative._limit_reason(s, prefs, current, reserve=1))


def due(s, current, *, weather=None, db=None, pause=None, prefs=None):
    row = outlook._row(s)
    data = outlook._data(row)
    active = _subscription(s, data)
    if not active:
        return
    origin, _, topic, _ = active
    at, key = _edition(active, current)
    if not at <= current < at + _WINDOW or not initiative._unused(s, key):
        if prefs and not pause and weather is None:
            upcoming = at if current < at else at + timedelta(days=1)
            if _reserve(s, prefs, current, upcoming) and initiative._unused(s, f"news_brief:{upcoming.date()}"):
                return BLOCKED
        return

    def blocked(reason):
        # Keep only the last reason code for this edition. Never copy conversation content.
        if db is None:
            return
        block = {"key": key, "reason": reason}
        if data.get("brief_block") != block:
            outlook._save(db, s, row, dict(data, brief_block=block), announce=False)
        return BLOCKED

    if reason := _pause(s, current, origin, pause):
        return blocked(reason)
    if capability_center.news_block(s, data):
        return blocked("permission")
    if city := data.get("brief_city"):
        schedule = json.loads(origin.payload)["model_route"]["brief_schedule"]
        request = ForecastRequest(origin.id, key, city, schedule.get("apple_weather") is True)
        if weather is None:
            return request
        if weather[0] != request:
            return
        rows, _ = _articles(s, current, topic, daily=True, balanced=True)
        forecast = request.forecast(weather[1], current)
        if not rows and not forecast:
            return blocked("missing")
        note = "按已保存城市查询。" + (forecast or f"{city}今天的气温预报暂未获取。")
        reply = _render("国内外新闻与气温", rows, weather=note)
        digest = _edition_digest(origin.id, rows, reply, current.isoformat())
        return origin, dict(key=key, trigger="news_brief", source_id=origin.id, refs=[],
                            reason="按你设置的每日新闻与气温简报整理。", reply=reply, weather_receipt=digest)
    if weather is not None:
        return
    rows, _ = _articles(s, current, topic, daily=True)
    if rows:
        return origin, dict(key=key, trigger="news_brief", source_id=origin.id, refs=[],
                            reason="按你设置的每日简报整理。", reply=_render(topic, rows))
    return blocked("empty")


def live(s, payload, at):
    data = outlook._data(outlook._row(s))
    active = _subscription(s, data)
    if not active or active[0].id != payload["model_route"]["source_turn_id"]:
        return False
    if data.get("brief_city"):
        sent = initiative._instant(payload.get("finished_at"))
        if (not sent or outlook._day(sent) != outlook._day(at) or capability_center.news_block(s, data)):
            return False
        rows, _ = _articles(s, at, active[2], daily=True, balanced=True)
        return payload["model_route"].get("weather_receipt") == _edition_digest(
            active[0].id, rows, payload["reply"], payload["finished_at"])
    rows, _ = _articles(s, at, active[2], daily=True)
    return bool(rows and payload["reply"] == _render(active[2], rows))
