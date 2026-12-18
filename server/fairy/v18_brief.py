"""Continue a daily news and temperature request within the original chat only."""
from datetime import UTC, datetime, timedelta
import json
import re

from . import brief_intent as intent, briefings, capability_center, initiative
from .store import Record


_RESUME = {"resume", "city", "change_city", "manual", "once", "locate"}
_APPROVAL = "确认保存城市用于订阅"


def _prior(s, sid, created_at, turn_id, words, action, *, command=False):
    # A linked progress check can bridge draft changes, never short approvals.
    fill = action in _RESUME or action in ("time", "edit")
    return briefings._prior(s, sid, created_at, turn_id,
                            through_location=command or action in _RESUME,
                            through_review=fill or words in intent.CANCEL_DRAFT or words == _APPROVAL)


def task(route, state, next_step):
    route["v18_task"] = dict(goal="每日新闻与气温简报", state=state, next_step=next_step)


def _fix(location):
    if location is None or location.purpose != "weather":
        return None, None
    if location.status != "city":
        return location.status, None
    if not -15 <= (datetime.now(UTC) - location.measured_at).total_seconds() <= 180:
        return "stale", None
    city = intent.city_name(location.city)
    return ("city", city) if city else ("unavailable", None)


def handle(service, turn, text, device_location):
    """Preview the intent. finish_turn repeats all authority checks under the owner lock."""
    if (turn.get("owner_chat") is not True or turn.get("call_only") or turn.get("media_ref")
            or turn.get("media_type", "text") != "text"):
        return
    words = intent.normalize(text)
    if not intent.weather_command(words):
        reply = intent.weather_reply(words)
        if not reply:
            return
        if reply[0] != "change_city":
            with service.db.sessions() as s:
                prior = _prior(s, turn.get("session_id") or "legacy", turn["created_at"], turn["id"], words, reply[0])
                if not prior or not prior[1].get("weather_draft"):
                    return
    # No external lookup until the confirmed subscription actually comes due.
    return service.finish_turn(turn["id"], briefing=True,
                               metadata=dict(briefings._ROUTE, _weather_input=_fix(device_location)))


def _blocked(route, why):
    task(route, "blocked", "检查权限后重新发起订阅")
    return why + "本次未设置，原订阅不变。"


def _recent(s, old, turn, refs):
    suppressed = initiative._suppressed(s)
    prior = initiative.eligible_owner_statement(s, old, suppressed, allow_brief=True)
    if (prior and timedelta(0) <= datetime.fromisoformat(turn.created_at) - datetime.fromisoformat(old.created_at)
            <= timedelta(minutes=15) and briefings._visible(s, prior["source_ids"], suppressed)):
        refs.extend([old.id, *prior["source_ids"]])
        return prior


def _draft(turn, source, refs, route, data, minute, period, start, city, notice, block):
    local = f"北京时间 {minute // 60:02}:{minute % 60:02} " if minute is not None else period
    description = f"拟每天{local}发送国内和国际要闻、气温预报。"
    if start:
        description = f"从 {start} 起，" + description
    reply = (f"本次城市为「{city}」。" if city else "") + notice + description
    apple = False
    if block:
        task(route, "blocked", "开启所需权限后回复「继续设置简报」")
        reply += block + "开启后请在本话题回复「继续设置简报」。"
    elif not city:
        task(route, "waiting_permission", "提供城市名或用手机获取一次城市")
        reply += "也可以直接告诉我城市名。" if notice else "请告诉我城市名。"
        if not notice:
            reply += "也可以在 iPhone 回复「使用当前城市」只获取本次城市。我不会在后台定位。"
    elif minute is None:
        task(route, "waiting_input", "补充每天发送的北京时间")
        reply += f"每天{period}几点发？请告诉我北京时间。"
    else:
        task(route, "waiting_confirmation", "确认保存城市用于订阅，或取消")
        if data.get("brief_turn"):
            reply += "确认后会替换原订阅。"
        from . import apple_services
        apple = bool(apple_services.settings("weather"))
        sources = "Apple 天气（按城市中心查询）和备用服务 Open-Meteo" if apple else " Open-Meteo "
        reply += (f"我会保存这个城市名，每天按它向{sources}查询预报，不会在后台定位。"
                  "同意请回复「确认保存城市用于订阅」，也可以更改时间或取消。")
    reply += "本次未设置，原订阅不变。" if data.get("brief_turn") else "本次未设置。"
    # The city appears only in the visible owner conversation until approved.
    # Bind the next answer to this exact prompt, time, permission and lineage.
    draft = dict(minute=minute, period=period, start=start, revision=data.get("revision", 0),
                 replacing=data.get("brief_turn"), blocked=bool(block))
    if apple:
        draft["apple_weather"] = True
    route["weather_draft"] = draft
    route["draft_receipt"] = briefings._receipt(turn.id, source, refs, [draft, reply])
    return reply


def _resume(s, turn, old, meta, refs, action, data):
    pending = meta["weather_draft"]
    prior = _recent(s, old, turn, refs)
    if not prior or meta.get("draft_receipt") != briefings._receipt(
            old.id, prior, prior["source_ids"], [pending, prior["reply"]]):
        return
    if pending["replacing"] != data.get("brief_turn"):
        return
    if pending["revision"] != data.get("revision", 0) and not (pending["blocked"] and action == "resume"):
        return
    # Use only the checked, immediately preceding application prompt, never
    # a location from another task or a previous general-purpose weather reply.
    match = re.match(r"本次城市为「([^」]+)」。", prior["reply"])
    city = intent.city_name(match[1]) if match else None
    return pending["minute"], pending["period"], pending["start"], city


def _inherited_time(s, turn, sid, old, meta, refs, data):
    # A correction may reuse a recent time, never consent or a city.
    if old and meta.get("provider") in ("iphone_location", "open-meteo", "weatherkit"):
        if prior := _recent(s, old, turn, refs):
            plan, _, _ = intent.weather_command(intent.normalize(prior["text"]))
            if plan.minute is not None:
                return plan.minute, "", briefings._start(old.created_at, plan.tomorrow)
    draft = meta.get("brief_draft")
    if (draft and draft["revision"] == data.get("revision", 0)
            and draft["replacing"] == data.get("brief_turn") and _recent(s, old, turn, refs)):
        return draft["minute"], draft["period"], draft["start"]
    if active := briefings._subscription(s, data):
        payload = json.loads(active[0].payload)
        if (payload.get("session_id") or "legacy") == sid:
            refs.extend([active[0].id, *payload["source_ids"]])
            return active[1], "", active[3]


def resolve(s, turn, source, words, route, refs, data):
    """Return a reply or an explicitly approved (plan, start date, city)."""
    status, located = route.pop("_weather_input")
    if status:
        route["location_result"] = status
    words = intent.normalize(words)
    sid = source.get("session_id") or "legacy"
    session = s.get(Record, sid)
    if (initiative._private(source) or (session and initiative._private(json.loads(session.payload)))
            or not briefings._visible(s, refs, initiative._suppressed(s))):
        return _blocked(route, "当前话题不允许主动联系。")
    command = intent.weather_command(words)
    action, value = intent.weather_reply(words) or (None, None)
    old, meta = _prior(s, sid, turn.created_at, turn.id, words, action, command=bool(command)) or (None, {})
    pending = meta.get("weather_draft")
    notice = ""
    block = capability_center.news_block(s, data)
    if command:
        plan, city, detail = command
        city = city or located
        minute, period = plan.minute, plan.period
        start = briefings._start(turn.created_at, plan.tomorrow)
        if detail and pending:
            if previous := _resume(s, turn, old, meta, refs, action, data):
                minute, period, start = previous[:3]
        elif detail and (previous := _inherited_time(s, turn, sid, old, meta, refs, data)):
            minute, period, start = previous
            notice = "沿用这个话题上次核对的时间。"
    elif pending and (previous := _resume(s, turn, old, meta, refs, action, data)):
        minute, period, start, city = previous
        if action == "decline":
            task(route, "cancelled", "已停止本次设置")
            return "已取消本次简报设置，原有订阅不变。"
        if action in ("time", "edit"):
            minute = intent.revised_time(words, period)
            if minute is not None:
                period = ""
        elif action in ("city", "change_city"):
            city = value
        elif action == "manual":
            city = None
            notice = "已停止定位。"
        elif action == "locate":
            city = located
        elif action == "once":
            city = None
            if located:
                notice = f"本次定位到{located}，不会保存为订阅城市。"
        elif (action == "save" and minute is not None and city and not status and not block
              and not pending["blocked"] and meta["v18_task"]["state"] == "waiting_confirmation"):
            if value is None or value == city:
                route["_apple_weather"] = pending.get("apple_weather") is True
                return intent.Plan("新闻", minute), start, city
            notice = "城市名与上条核对结果不一致。"
    elif action == "change_city" and data.get("brief_city") and (
            previous := _inherited_time(s, turn, sid, old, meta, refs, data)):
        minute, period, start = previous
        city = value
    else:
        return _blocked(route, "之前的设置请求已失效，请重新发起订阅。")
    if not city and status and status != "city":
        notice = {
            "denied": ("手机没有授予定位权限。可在 iPhone 的「设置 → 隐私与安全性 → 定位服务 → Fairy」"
                       "允许使用期间访问，再回复「使用当前城市」。"),
            "restricted": "手机定位受系统限制。",
            "stale": "本次城市信息已过期。可以回复「使用当前城市」重试。",
            "unavailable": "本次未能取得手机城市。可以在 iPhone 前台回复「使用当前城市」重试。",
        }.get(status, "")
    return _draft(turn, source, refs, route, data, minute, period, start, city, notice, block)
