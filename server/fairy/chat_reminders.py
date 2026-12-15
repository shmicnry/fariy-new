"""Resolve explicit, one-time reminder requests locally in the originating topic."""

import json
import os
import re
import unicodedata
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select, text as sql, tuple_

from .persona import is_assistant_name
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


def previous_turn(service, turn, *, skip_deliveries=True):
    with service.db.sessions() as session:
        row = session.scalar(select(Record).where(
            Record.scope == "owner", Record.kind == "turn",
            Record.status != "call_summary",
            sql("payload::jsonb#>>'{model_route,provider}' IS DISTINCT FROM 'reminder_due'") if skip_deliveries else True,
            tuple_(Record.created_at, Record.id) < (turn["created_at"], turn["id"]),
            sql("coalesce(payload::jsonb->>'session_id','legacy') = :topic").bindparams(topic=turn.get("session_id") or "legacy"),
        ).order_by(Record.created_at.desc(), Record.id.desc()).limit(1))
        if row and row.status == "completed":
            data = json.loads(row.payload)
            if not data.get("hidden_roles"):
                return {**data, "id": row.id, "revision": row.revision}
    return None


def consume_draft(session, draft_id):
    row = session.get(Record, draft_id)
    if not row or row.status != "completed":
        return False
    data = json.loads(row.payload)
    draft = data.get("reminder") or {}
    if draft.get("state") != "pending" or data.get("hidden_roles"):
        return False
    # Check all prior versions under the same writer lock as the new receipt.
    # A deleted request cannot be authorized by its still-visible rewording.
    if sources := draft.get("proposal_ids"):
        visible = session.scalars(select(Record.id).where(
            Record.id.in_(sources), Record.kind == "turn", Record.scope == "owner", Record.status == "completed",
            sql("coalesce(payload::jsonb->'hidden_roles', '[]'::jsonb) = '[]'::jsonb"),
            sql("coalesce(payload::jsonb->>'session_id','legacy') = :topic").bindparams(topic=data.get("session_id") or "legacy"),
        )).all()
        if len(visible) != len(sources):
            return False
    data["reminder"] = {"state": "resolved"}
    row.payload = json.dumps(data, ensure_ascii=False)
    row.revision += 1
    return True


def request_parts(phrase):
    # A polite question with a concrete task and time is an actionable request.
    polite = re.fullmatch(r"(?:请问)?(?:你)?(?:可不可以|能不能|可以|能否|能)(.+?)(?:吗|么)?[?？]?", phrase)
    if polite:
        parsed = _request_parts(polite[1])
        return parsed if parsed and all(parsed) else None
    return _request_parts(phrase)


def _request_parts(phrase):
    if re.search(r"(?:是什么意思|怎么翻译|怎么说|这句话|吗|[?？])$", phrase):
        return None
    marker = re.search(r"提醒我|(?:给我|向我)(?:发送|发个|发一条)提醒", phrase)
    if not marker:
        return None
    prefix, task = phrase[:marker.start()], phrase[marker.end():].lstrip("，,、 ")
    prefix = POLITE.sub("", prefix.strip()).strip()
    if prefix:
        timing = expand_day(re.sub(r"(?:的时候|钟)?[,，\s]*(?:请|记得)?$", "", prefix))
        if not (WHEN.fullmatch(timing) or RELATIVE.fullmatch(timing)):
            return None
        return task.strip(), timing
    task = task.strip()
    trailing = re.split(r"[,，]", task)
    if len(trailing) == 2:
        title, timing = (part.strip() for part in trailing)
        timing = expand_day(timing)
        if WHEN.fullmatch(timing) or RELATIVE.fullmatch(timing):
            return title, timing
    task = expand_day(task.removeprefix("在"))
    timing = RELATIVE.match(task) or WHEN.match(task)
    if timing:
        return TAIL.sub("", task[timing.end():]), timing[0]
    return task, ""


TODO_PREFIX = re.compile(
    r"(?:(?:请|麻烦)?(?:你)?(?:帮我|给我)?(?:添加|加|记下|记|创建|新建|新增|设置)"
    r"(?:一?[个条张项份])?待办(?:事项|卡片)?[，,：:\s]*|待办(?:事项|卡片)?[，,：:\s]+)"
)
TODO_SUFFIX = re.compile(r"(?:请|麻烦)?(?:你)?(?:帮我|给我)?把(.+?)(?:加入|添加到|加到)待办(?:事项|列表)?")
NO_TODO_ALERT = re.compile(r"(?:请)?(?:不要|不用|不需要|别|无需|不必)(?:再|给我|定时|设置?)?提醒(?:我)?(?:了)?")


def todo_parts(phrase):
    """Require an explicit to-do marker. None for the time means no schedule was requested."""
    if phrase.endswith(("吗", "么", "？", "?", "是什么意思", "怎么翻译", "怎么说", "这句话")):
        return None
    prefix = TODO_PREFIX.match(phrase)
    if prefix:
        body = phrase[prefix.end():].strip()
    else:
        suffix = TODO_SUFFIX.fullmatch(phrase)
        if not suffix:
            return None
        body = suffix[1].strip()
    if body.startswith(("怎么", "如何", "是什么", "有哪些", "有什么")):
        return None
    # A date in the task can be a deadline without authorizing an alert.
    if NO_TODO_ALERT.search(body):
        title = NO_TODO_ALERT.sub("", body).strip(",，、 ")
        timing = expand_day(title)
        if WHEN.fullmatch(timing) or RELATIVE.fullmatch(timing) or PART.fullmatch(timing):
            return "", None
        return title, None
    # "记个待办，交材料，明天三点提醒我" and "待办：买菜，明早八点".
    if "," in body:
        title, tail = body.rsplit(",", 1)
        tail = expand_day(tail.strip().removesuffix("提醒我").strip())
        if (WHEN.fullmatch(tail) or RELATIVE.fullmatch(tail) or PART.fullmatch(tail)) and title.strip():
            return title.strip(), tail
    timed = request_parts(body)
    if timed:
        return timed
    body = expand_day(body)
    timing = RELATIVE.match(body) or WHEN.match(body) or PART.match(body)
    if timing and timing[0]:
        return TAIL.sub("", body[timing.end():]), timing[0]
    return body, None


def reminder_input(text, *, spoken=False):
    """Only strip an explicit address for local reminder handling, never for history."""
    if not re.search("提醒|待办|记一下|闹钟|叫醒|喊醒|起床|叫我|喊我|把我[叫喊]醒|便笺|便签|笔记|备忘录|纪念日|生日|确认|卡片", text):
        return text
    address = re.match(r"^\s*([\w-]{1,32}?)(?:[ \t]*[,，、:：。]\s*|[ \t]+|"
                       r"(?=今天|明天|后天|明早|今早|请|帮我|给我|麻烦|记个|你[有会能可]))", text)
    if address and is_assistant_name(address[1], spoken=spoken):
        return text[address.end():]
    return text


WAKE_ACTION = r"(?:[叫喊]醒我|[叫喊]我(?:起床|起来)|把我[叫喊]醒|提醒我起床)"
WAKE_END = r"(?:一下)?[,，]?(?:吧|吗|么|啊|呀|好吗|好不好|行吗|可以吗|谢谢你?)?[?？]?"
WAKE_POLITE = r"(?:能不能|可不可以|能否|可以|能|记得)"


def unparsed_wake_request(text):
    """An incomplete or misheard wake request is never an execution receipt."""
    words = unicodedata.normalize("NFKC", text).strip().rstrip("!。?")
    check = re.sub(r"能不能|可不可以|好不好", "", words)
    if re.search(r"别|不|禁止|取消|翻译|说|问|解释|为什么|[「」“”‘’]", check):
        return False
    return bool(re.fullmatch(
        r".{0,24}(?:[今明后]天|明早|明晚|点|时|分钟后|\d:\d\d).{0,18}"
        rf"{WAKE_ACTION}{WAKE_END}", words,
    ))


def wake_expression(phrase):
    polite = rf"(?:请问|麻烦|请)?(?:你)?{WAKE_POLITE}?(?:帮我)?(?:在)?"
    phrase = re.sub(r"(?<!\d) | (?!\d)", "", re.sub(r"[ \t]+", " ", phrase))
    match = re.fullmatch(
        rf"{polite}(.*?)(?:的时候|(?<=[点分半刻])时)?[,，]?(?:请|你?{WAKE_POLITE})?{WAKE_ACTION}{WAKE_END}", phrase,
    )
    if not match:
        match = re.fullmatch(rf"{polite}{WAKE_ACTION}[,，]?(?:在)?(.*?){WAKE_END}", phrase)
    if not match:
        match = re.fullmatch(rf"{polite}提醒我(?:在)?(.*?)起床{WAKE_END}", phrase)
    if match:
        expression = expand_day(match[1].strip().removesuffix("钟"))
        if (PART.fullmatch(expression) or WHEN.fullmatch(expression) or RELATIVE.fullmatch(expression)):
            return expression
    return None


def resolve_wake_time(expression, now):
    if PART.fullmatch(expression):
        return None, f"{expression}想让我几点叫醒你？"
    clock = WHEN.fullmatch(expression)
    if not clock:
        return resolve_time(expression, now)
    if clock["period"] is None and clock["digital"] is None and 1 <= number(clock["h"]) < 12:
        expression = (clock["day"] or "") + "早上" + expression[clock.start("h"):]
    date, question = resolve_time(expression, now)
    if question and not clock["day"]:
        return resolve_time("明天" + expression, now)
    return date, question


CANCEL = {"算了", "取消", "不用了", "取消提醒", "取消这个提醒", "把提醒取消", "不用提醒我了", "算了,不用提醒我了"}
TODO_CANCEL = {"取消待办", "取消这个待办", "取消这条待办", "把待办取消"}
REFERENCE = {"", "这个", "这件事", "那个", "那件事", "这件事情", "做这件事", "做那件事", "一下", "我一下"}
CONFIRM = {"对", "对的", "是", "是的", "好", "好的", "确认", "没错"}
MOVE = re.compile(r"(?:那就|那|请|帮我)?(?:把(?:这个|这条)?提醒)?改(?:到|成|为)(.+?)(?:吧)?$")


def expand_day(expression):
    for short, full in (("明早", "明天上午"), ("明晚", "明天晚上"), ("今晚", "今天晚上"), ("今早", "今天上午")):
        if expression.startswith(short):
            return full + expression[len(short):]
    return expression


def edit_expression(expression, original):
    if RELATIVE.fullmatch(expression):
        return expression
    clock = WHEN.fullmatch(expression)
    part = clock or PART.fullmatch(expression)
    if not part:
        return None
    day = part["day"] or original.date().isoformat()
    if clock:
        return day + (part["period"] or "") + expression[clock.start("h"):]
    if part["period"]:
        return f"{day}{part['period']}{original.hour % 12 or 12}点{original.minute}分"
    return f"{day} {original:%H:%M}"


def apply_edit(service, session, reminder, reply):
    """Apply an edit inside the same owner transaction as its turn and receipt."""
    result = dict(reminder)
    source_id = result.pop("edit")
    source = session.get(Record, source_id)
    changed = "这条提醒已有变化，请查看当前的提醒记录。"
    if not source or source.scope != "owner" or source.kind != "turn" or source.status != "completed":
        return None, changed
    data = json.loads(source.payload)
    previous = data.get("reminder") or {}
    if data.get("hidden_roles") or not previous.get("card_id"):
        return None, changed
    card = session.get(Record, previous["card_id"])
    if not card or card.scope != "owner" or card.kind != "card" or card.status != "active":
        return None, changed
    payload = json.loads(card.payload)
    if payload.get("reminded_at"):
        return None, "这条提醒已经到点并已送达提醒中心。需要再提醒一次，可以告诉我新的时间。"
    if (payload.get("subtype") != previous.get("subtype", "reminder")
            or payload.get("remind_at") != previous.get("remind_at")
            or card.revision != previous.get("card_revision", 1)):
        return None, changed
    if result["state"] == "pending":
        result["edit_target"] = source_id
        return result, reply
    payload["remind_at"] = result.get("remind_at")
    payload.pop("chat_revision", None)
    payload.pop("snoozed_turn_id", None)
    if payload["subtype"] == "todo":
        payload["todo_reminder"] = bool(payload["remind_at"])
    if result["state"] == "cancelled":
        card.status = "cancelled"
        payload["cancelled_at"] = datetime.now(timezone.utc).isoformat()
    card.payload = json.dumps(payload, ensure_ascii=False)
    card.revision += 1
    service.db.emit(session, "owner", "card.updated", {"id": card.id, "revision": card.revision})
    return {**result, "card_id": card.id, "card_revision": card.revision}, reply


def clarify_time(expression, phrase):
    phrase = expand_day(phrase)
    if RELATIVE.fullmatch(phrase):
        return phrase
    clock = WHEN.fullmatch(phrase)
    new = clock or (PART.fullmatch(phrase) if phrase else None)
    if not new:
        return None
    earlier = WHEN.fullmatch(expression) or PART.fullmatch(expression)
    if not earlier:
        return phrase
    day = new["day"] or earlier["day"] or ""
    period = new["period"] or (earlier["period"] if not clock or not clock["digital"] else "") or ""
    timing = clock or (earlier if "h" in earlier.groupdict() else None)
    return day + period + (timing[0][timing.start("h"):] if timing else "")


def ask_for_title(service, turn, prior, expression, zone, due, subtype):
    candidate = re.fullmatch(r"我(?:要|需要|得|打算)([^，,。！？!?；;、\n]{2,80})[。！!]?", (prior or {}).get("text", ""))
    task = candidate[1] if candidate and not re.search("然后|还要|还得|或者|并且", candidate[1]) else ""
    snapshot = {prior["id"]: prior["revision"]} if task else None
    reminder = {"state": "pending", "title": task, "subtype": subtype, "expression": expression, "timezone": zone.key,
                "awaiting_title": True}
    if due:
        reminder["fixed_time"] = due.isoformat()
    if snapshot:
        reminder["suggested_source"] = snapshot
    when = due.strftime("%m月%d日 %H:%M") if due else ""
    reply = f"你想让我{when}提醒你“{task}”，对吗？" if task else f"{when}要提醒你做什么？"
    if subtype == "todo" and expression is None:
        reply = f"要把「{task}」记为待办吗？" if task else "要在待办里记下什么？"
    return service.finish_turn(turn["id"], text=reply, reminder=reminder, snapshot=snapshot)


def finish_chat_reminder(service, turn, timezone_name=None):
    phrase = unicodedata.normalize("NFKC", turn["text"]).strip().strip("。!！").strip()
    wake = wake_expression(phrase)
    todo = todo_parts(phrase)
    parts = ("起床", wake) if wake is not None else todo or request_parts(phrase)
    draft_id = edit = snapshot = None
    prior = previous_turn(service, turn) if parts is None or parts[0] in REFERENCE else None
    previous = (prior or {}).get("reminder") or {}
    subtype = "todo" if todo else "reminder"
    if parts is None:
        subtype = previous.get("subtype", "reminder")
        if subtype == "anniversary" and previous.get("state") == "pending":
            from .chat_anniversaries import continue_draft
            return continue_draft(service, turn, phrase, previous, prior["id"])
        if subtype not in ("todo", "reminder"):
            return None
    wake_up = subtype == "reminder" and (parts[0] == "起床" if parts is not None else previous.get("wake_up") is True)
    cancelling = phrase in CANCEL or (subtype == "todo" and phrase in TODO_CANCEL)
    if parts is not None:
        task, expression = parts
        if (not todo and task in REFERENCE and expression and previous.get("subtype") == "todo"
                and previous.get("state") == "created" and previous.get("card_id") and not previous.get("remind_at")):
            # The very next "明早九点提醒我" schedules the undated card in place.
            subtype, task, edit = "todo", previous["title"], prior["id"]
            timezone_name = previous.get("timezone") or timezone_name
    elif previous.get("state") == "pending":
        draft_id = prior["id"]
        timezone_name = previous.get("timezone") or timezone_name
        if cancelling:
            return service.finish_turn(turn["id"], text="好的，已取消这次提醒请求。",
                                       reminder={"state": "cancelled"}, reminder_draft_id=draft_id)
        task, expression = previous["title"], previous["expression"]
        edit = previous.get("edit_target")
        if previous.get("awaiting_title"):
            if phrase in ("不", "不对", "不是", "不是这件事"):
                draft = {k: v for k, v in previous.items() if k != "suggested_source"}
                draft["title"] = ""
                return service.finish_turn(turn["id"], text="好，那要提醒你做什么？",
                                           reminder=draft, reminder_draft_id=draft_id)
            if previous.get("suggested_source") and phrase in CONFIRM:
                snapshot = previous["suggested_source"]
            elif (not phrase or phrase in CONFIRM | REFERENCE or len(phrase) > 200
                  or re.search(r"[？?]|^(?:为什么|怎么|你能|你会)", phrase)):
                return None
            else:
                task = phrase
        else:
            snapshot = previous.get("suggested_source")
            expression = clarify_time(expression, phrase)
            if expression is None:
                return None
    elif previous.get("state") in ("created", "rescheduled") and previous.get("card_id"):
        task = previous["title"]
        edit = prior["id"]
        timezone_name = previous.get("timezone") or timezone_name
        if cancelling:
            label = "待办" if subtype == "todo" else "提醒"
            return service.finish_turn(turn["id"], text=f"好，已取消“{task}”的{label}。",
                                       reminder={"state": "cancelled", "title": task, "edit": edit,
                                                 "subtype": subtype, "wake_up": wake_up})
        move = MOVE.fullmatch(phrase)
        if subtype == "todo" and not previous.get("remind_at"):
            expression = clarify_time("", move[1] if move else phrase)
        elif not move:
            return None
        else:
            expression = edit_expression(expand_day(move[1]), datetime.fromisoformat(previous["remind_at"]))
        if not expression:
            return None
    else:
        return None
    zone = local_zone(timezone_name)
    if zone is None:
        return service.finish_turn(turn["id"], text="未能识别设备或服务器的时区，请检查时区设置后重新发送。")
    instant = datetime.fromisoformat(turn["created_at"]).astimezone(zone)
    fixed_time = previous.get("fixed_time") if draft_id else None
    if subtype == "todo" and expression is None:
        due, question = None, None
    elif fixed_time:
        due = datetime.fromisoformat(fixed_time)
        question = "这个时间已经过去了。想换到什么时候？" if due <= instant else None
    else:
        due, question = (resolve_wake_time if wake_up else resolve_time)(expression, instant)
    if parts is not None and task in REFERENCE and not edit:
        return ask_for_title(service, turn, prior, expression, zone, due, subtype)
    if not task or len(task) > 2000:
        return service.finish_turn(turn["id"], text="请把提醒内容和时间一起告诉我，例如“明天下午三点提醒我喝水”。")
    reminder = {"title": task, "timezone": zone.key, "subtype": subtype}
    zone_label = "北京时间" if zone.key == "Asia/Shanghai" else zone.key
    if wake_up:
        reminder["wake_up"] = True
    if edit:
        reminder["edit"] = edit
    if question:
        if snapshot:
            reminder["suggested_source"] = snapshot
        if draft_id:
            reminder["proposal_ids"] = [*previous.get("proposal_ids", []), draft_id]
        reminder.update(state="pending", expression=expression, options=clarification_options(expression, instant))
        reply = f"关于“{task}”，{question}（{zone_label}）"
    elif due is None:
        reminder.update(state="created", remind_at=None)
        reply = f"已记为待办「{task}」，还没定提醒时间。可以接着告诉我几点提醒你。"
    else:
        reminder.update(state="rescheduled" if edit else "created", remind_at=due.isoformat())
        reply = (f"好，“{task}”改到 {due:%Y-%m-%d %H:%M}（{zone_label}）提醒你。" if edit else
                 f"已创建“{task}”提醒，时间是 {due:%Y-%m-%d %H:%M}（{zone_label}）。")
        if subtype == "todo":
            reply = f"待办「{task}」记好了，{due:%m月%d日 %H:%M}（{zone_label}）我会发卡片提醒你。"
        elif wake_up:
            reply = f"好，{due:%m月%d日 %H:%M}（{zone_label}）叫你起床。"
    return service.finish_turn(turn["id"], text=reply, reminder=reminder, reminder_draft_id=draft_id, snapshot=snapshot)
