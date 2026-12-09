"""Resolve explicit, one-time reminder requests locally in the originating topic."""

import json
import os
import re
import unicodedata
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select, text as sql

from .store import Record


NUM = r"(?:\d{1,2}|[零〇一二两三四五六七八九十]{1,3})"
DAY = r"(?:今天|明天|后天|\d{4}-\d{1,2}-\d{1,2}|(?:\d{4}年)?\d{1,2}月\d{1,2}[日号])"
PERIOD = r"(?:凌晨|早上|早晨|上午|中午|下午|傍晚|晚上)"
CLOCK = rf"(?P<h>{NUM})(?:点(?P<m>半|一刻|三刻|{NUM}分?)?|时(?P<minutes>{NUM}分)?|:(?P<digital>\d{{2}}))"
WHEN = re.compile(rf"(?P<day>{DAY})?\s*(?P<period>{PERIOD})?{CLOCK}")
RELATIVE = re.compile(rf"(?:(?P<n>{NUM})(?P<unit>分钟|个?小时)|(?P<half>半个?小时))后")
PART = re.compile(rf"(?P<day>{DAY})?(?P<period>{PERIOD})?")
TAIL = re.compile(r"^(?:的时候|的时候请|时请|时候|钟|时)?[,，、\s]*")
POLITE = re.compile(r"^(?:请|麻烦)?(?:你)?(?:帮我|给我)?(?:在)?")
DIGITS = dict(zip("零一二三四五六七八九", range(10)), 两=2, 〇=0)


def number(word):
    if word.isdecimal():
        return int(word)
    if "十" in word:
        tens, _, units = word.partition("十")
        return DIGITS.get(tens, 1 if not tens else 100) * 10 + DIGITS.get(units, 0 if not units else 100)
    return int("".join(str(DIGITS[c]) for c in word))


def local_zone(name):
    try:
        return ZoneInfo(name or os.getenv("FAIRY_DAY_TIMEZONE") or "Asia/Shanghai")
    except (ValueError, ZoneInfoNotFoundError, TypeError):
        return None


def local_day(word, today):
    if word in (None, "今天", "明天", "后天"):
        return today + timedelta(days={None: 0, "今天": 0, "明天": 1, "后天": 2}[word])
    parts = [int(value) for value in re.findall(r"\d+", word)]
    return date(*(parts if len(parts) == 3 else [today.year, *parts]))


def resolve_time(expression, now):
    relative = RELATIVE.fullmatch(expression)
    if relative:
        minutes = 30 if relative["half"] else number(relative["n"]) * (1 if relative["unit"] == "分钟" else 60)
        if minutes > 0:
            return (now.astimezone(timezone.utc) + timedelta(minutes=minutes)).astimezone(now.tzinfo), None
    match = WHEN.fullmatch(expression)
    if not match:
        return None, "请告诉我具体日期和时间，例如“明天下午三点”。"
    hour = number(match["h"])
    suffix = match["m"] or match["minutes"] or match["digital"] or "0"
    minute = {"半": 30, "一刻": 15, "三刻": 45}.get(suffix)
    if minute is None:
        minute = number(suffix.removesuffix("分"))
    period = match["period"]
    if hour > 23 or minute > 59 or (period and not 1 <= hour <= 12):
        return None, "这个时间无法识别，请用 24 小时制重新告诉我。"
    if not period and not match["digital"] and 1 <= hour <= 12:
        return None, f"你指的是哪一天的{hour}点？请说明凌晨、上午或下午，例如“明天下午{hour}点”。"
    if period in ("下午", "傍晚", "晚上") and hour < 12:
        hour += 12
    elif period in ("凌晨", "早上", "早晨", "上午", "晚上") and hour == 12:
        hour = 0
    elif period == "中午" and hour <= 3:
        hour += 12
    try:
        day = local_day(match["day"], now.date())
        result = datetime(day.year, day.month, day.day, hour, minute, tzinfo=now.tzinfo)
    except ValueError:
        return None, "这个日期无效，请重新告诉我日期和时间。"
    if result.utcoffset() != result.replace(fold=1).utcoffset():
        return None, "这个时间遇到夏令时切换，请选择另一个时间。"
    if result <= now:
        return None, "这个时间已经过去，请重新告诉我未来的日期和时间。"
    return result, None


def clarification_options(expression, now):
    clock = WHEN.fullmatch(expression)
    if not clock or clock["period"] or clock["digital"] or not 1 <= number(clock["h"]) <= 12:
        return []
    try:
        first_day = local_day(clock["day"], now.date())
    except ValueError:
        return []
    options = []
    for offset in range(1 if clock["day"] else 2):
        day = first_day + timedelta(days=offset)
        for period in ("上午", "下午"):
            due, _ = resolve_time(f"{day}{period}{clock[0][clock.start('h'):]}", now)
            if due:
                options.append(due.strftime("%Y-%m-%d %H:%M"))
    return options[:2]


def prior_draft(service, turn):
    with service.db.sessions() as session:
        row = session.scalar(select(Record).where(
            Record.scope == "owner", Record.kind == "turn", Record.id != turn["id"],
            sql("coalesce(payload::jsonb->>'session_id','legacy') = :topic").bindparams(topic=turn.get("session_id") or "legacy"),
        ).order_by(Record.created_at.desc(), Record.id.desc()).limit(1))
        if row and row.status == "completed":
            data = json.loads(row.payload)
            reminder = data.get("reminder") or {}
            if reminder.get("state") == "pending" and not data.get("hidden_roles"):
                return {**reminder, "turn_id": row.id}
    return None


def consume_draft(session, draft_id):
    row = session.get(Record, draft_id)
    if not row or row.status != "completed":
        return False
    data = json.loads(row.payload)
    if (data.get("reminder") or {}).get("state") != "pending" or data.get("hidden_roles"):
        return False
    data["reminder"] = {"state": "resolved"}
    row.payload = json.dumps(data, ensure_ascii=False)
    row.revision += 1
    return True


def request_parts(phrase):
    if re.search(r"(?:是什么意思|怎么翻译|怎么说|这句话|吗|[?？])$", phrase):
        return None
    prefix, marker, task = phrase.partition("提醒我")
    if not marker:
        return None
    prefix = POLITE.sub("", prefix.strip()).strip()
    if prefix:
        timing = re.sub(r"(?:的时候|钟)?[,，\s]*(?:请|记得)?$", "", prefix)
        if not (WHEN.fullmatch(timing) or RELATIVE.fullmatch(timing)):
            return None
        return task.strip(), timing
    task = task.strip()
    trailing = re.split(r"[,，]", task)
    if len(trailing) == 2:
        title, timing = (part.strip() for part in trailing)
        if WHEN.fullmatch(timing) or RELATIVE.fullmatch(timing):
            return title, timing
    task = task.removeprefix("在")
    timing = RELATIVE.match(task) or WHEN.match(task)
    if timing:
        return TAIL.sub("", task[timing.end():]), timing[0]
    return task, ""


def finish_chat_reminder(service, turn, timezone_name=None):
    phrase = unicodedata.normalize("NFKC", turn["text"]).strip().strip("。!！").strip()
    parts = request_parts(phrase)
    draft_id = None
    if parts is None:
        clock = WHEN.fullmatch(phrase)
        partial = PART.fullmatch(phrase) if phrase else None
        cancel = phrase in ("算了", "取消", "不用了", "取消提醒")
        if not (clock or partial or RELATIVE.fullmatch(phrase) or cancel):
            return None
        draft = prior_draft(service, turn)
        if not draft:
            return None
        draft_id = draft["turn_id"]
        if cancel:
            return service.finish_turn(turn["id"], text="好的，已取消这次提醒请求。",
                                       reminder={"state": "cancelled"}, reminder_draft_id=draft_id)
        task = draft["title"]
        expression = phrase
        previous = WHEN.fullmatch(draft["expression"]) or PART.fullmatch(draft["expression"])
        if previous and (clock or partial):
            new = clock or partial
            day = new["day"] or previous["day"] or ""
            period = new["period"] or (previous["period"] if not clock or not clock["digital"] else "") or ""
            timing = clock or (previous if "h" in previous.groupdict() else None)
            expression = day + period + (timing[0][timing.start("h"):] if timing else "")
        timezone_name = draft.get("timezone") or timezone_name
    else:
        task, expression = parts
    if not task or len(task) > 2000:
        return service.finish_turn(turn["id"], text="请把提醒内容和时间一起告诉我，例如“明天下午三点提醒我喝水”。")
    zone = local_zone(timezone_name)
    if zone is None:
        return service.finish_turn(turn["id"], text="未能识别设备或服务器的时区，请检查时区设置后重新发送。")
    instant = datetime.fromisoformat(turn["created_at"]).astimezone(zone)
    due, question = resolve_time(expression, instant)
    if question:
        reminder = {"state": "pending", "title": task, "expression": expression, "timezone": zone.key}
        reminder["options"] = clarification_options(expression, instant)
        return service.finish_turn(turn["id"], text=f"关于“{task}”，{question}（{zone.key}）", reminder=reminder, reminder_draft_id=draft_id)
    reminder = {"state": "created", "title": task, "remind_at": due.isoformat(), "timezone": zone.key}
    reply = f"已创建“{task}”提醒，时间是 {due:%Y-%m-%d %H:%M}（{zone.key}）。"
    return service.finish_turn(turn["id"], text=reply, reminder=reminder, reminder_draft_id=draft_id)
