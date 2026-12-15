"""Owner reminder proposals, confirmations and multi-clause schedules."""
import re
import unicodedata
from datetime import datetime, timedelta, timezone

from .card_intent import personal_plan
from .chat_reminders import (
    CANCEL, DAY, PERIOD, POLITE, REFERENCE, RELATIVE, WHEN,
    clarification_options, expand_day, finish_chat_reminder, local_zone, number, previous_turn, resolve_time,
)

_ROUTE = {"provider": "reminders", "cloud_used": False}
_ACTION = r"(?:请|麻烦你?|记得|到时候|到时|别忘了)?(?:都|分别)?提醒我(?:一下)?"
_END = re.compile(r"(?<=[,、;。!\s])" + _ACTION + r"(?:哦|呀|吧|啊)?$")
_START = re.compile("^" + _ACTION + r"[,、\s]*")
_DEADLINE = re.compile(r"^(?:之前|以前|前(?!往|台|来|进|去|门|后))")
_BOUNDARY = re.compile(r"(?:(?:[,、;。!\n]+\s*)?(?:然后|还有|另外|接着|以及|再)|[,、;。!\n]+)\s*(?:我|在)?$")
_UNSAFE = re.compile(
    r"""[?"“”‘’「」《》]|如果|可能|也许|或者|不一定|取消|不用|不必|无需|不要|不需要|别再|别提醒|不提醒|"""
    r"翻译|这句话|举例|他说|她说|转述|怎么|如何|每天|每周|每月|每年|闹钟|叫醒|起床|提前|[吗么呢]$"
)
_APPROVE = {"确认", "好", "好的", "可以", "就按这个时间", "按这个时间", "确认设置"}
_DECLINE = CANCEL | {"不", "不用", "不要", "先不设", "不确认"}
_SEPARATORS = " ,、;。!\n"
_FOLLOWUP = re.compile(
    r"(?:你(?:不应该|不该|是不是应该|怎么没|为什么没|不是应该)|(?:请|麻烦你?)?)"
    r"(?:给我|帮我)(?:建|创建|加|添加|设|设置)(?:一?[个条])?(?:定时)?提醒(?:吗|么|呢|吧|呀)?[?]?"
)


def _offer(service, turn, plan, timezone_name):
    title, clock = plan
    zone = local_zone(timezone_name)
    if not zone:
        return _ask(service, turn, "请检查设备时区。")
    now = datetime.fromisoformat(turn["created_at"]).astimezone(zone)
    due, error = resolve_time(clock[0], now)
    if due:
        draft = dict(state="pending", subtype="schedule", target="reminder", inferred=True,
                     schedule=[[title, due.isoformat()]], timezone=zone.key)
        reply = f"要我在 {due:%m月%d日 %H:%M} 提醒你「{title}」吗？还没设置，回复「确认」即可。"
    else:
        options = clarification_options(clock[0], now)
        if not options:
            return _ask(service, turn, error)
        draft = dict(state="pending", subtype="reminder", timezone=zone.key, title=title, options=options,
                     expression=_anchored(clock, options))
        reply = _choices(title, options)
    return service.finish_turn(turn["id"], text=reply, reminder=draft, metadata=_ROUTE)


def _anchored(clock, options):
    # Keep the proposed calendar date even if the owner answers after midnight.
    day = options[0].split()[0]
    if all(option.startswith(day) for option in options):
        return day + " " + clock[0][clock.start("h"):]
    return clock[0]


def _choices(title, options):
    if len(options) == 1:
        return f"要我在 {options[0]} 提醒你「{title}」吗？还没设置，选中时间即可创建。"
    day, first = options[0].split()
    second = options[1].removeprefix(day + " ")
    return f"「{title}」想让我在 {day} 的 {first} 还是 {second} 提醒你？还没设置，选好时间就能创建。"


def _without_proposal(service, turn, draft):
    if (draft.get("state") in ("created", "rescheduled") and draft.get("card_id")
            and draft.get("remind_at") and draft.get("title")):
        when = datetime.fromisoformat(draft["remind_at"])
        return service.finish_turn(turn["id"], metadata=_ROUTE,
                                   text=f"上一条回执是 {when:%m月%d日 %H:%M} 提醒你「{draft['title']}」。这次没有重复创建。")
    return service.finish_turn(turn["id"], metadata=_ROUTE,
                               text="我能设置提醒。请告诉我具体时间和事项，比如「明早八点半提醒我出发」。")


def _ask(service, turn, reason):
    return service.finish_turn(turn["id"], text=f"{reason} 还没设置提醒，请把每件事和对应的提醒时间一起发给我。",
                               reminder={"state": "needs_clarification"}, metadata=_ROUTE)


def _save(service, turn, tasks, draft_id=None):
    lines = [f"{n}. {datetime.fromisoformat(stamp):%m月%d日 %H:%M}　{title}"
             for n, (title, stamp) in enumerate(tasks, 1)]
    return service.finish_turn(turn["id"], text="已设置，到点我会在这里提醒你。\n" + "\n".join(lines),
                               todo_batch=tasks, reminder_draft_id=draft_id, metadata=_ROUTE)


def _continue(service, turn, phrase):
    # A reply to a just-delivered card must not confirm an older proposal.
    prior = previous_turn(service, turn, skip_deliveries=False)
    draft = (prior or {}).get("reminder") or {}
    followup = phrase not in _APPROVE | _DECLINE
    schedule = draft.get("subtype") == "schedule"
    choices = draft.get("subtype") == "reminder" and draft.get("options")
    if draft.get("state") != "pending" or not (schedule or choices):
        return _without_proposal(service, turn, draft) if followup else None

    def finish(text, reminder):
        return service.finish_turn(turn["id"], text=text, reminder=reminder,
                                   reminder_draft_id=prior["id"], metadata=_ROUTE)

    if phrase in _DECLINE:
        return finish("好，这次不设置提醒。", {"state": "cancelled"})
    now = datetime.fromisoformat(turn["created_at"])
    if choices:
        local = now.astimezone(local_zone(draft["timezone"])).strftime("%Y-%m-%d %H:%M")
        options = [stamp for stamp in choices if stamp > local]
        if not options:
            return finish("提醒时间已过，还没设置。请重新告诉我时间。", {"state": "cancelled"})
        expression = _anchored(WHEN.fullmatch(draft["expression"]), options)
        return finish(_choices(draft["title"], options), {**draft, "options": options, "expression": expression})
    tasks = draft["schedule"]
    if any(datetime.fromisoformat(stamp) <= now for _, stamp in tasks):
        return finish("有一项的提醒时间已过，整组都还没设置。请重新告诉我时间。", {"state": "cancelled"})
    # A question cannot confirm a proposal, nor can a singular request approve a batch.
    if followup and (not draft.get("inferred") or phrase.startswith("你") or phrase.endswith(("吗", "么", "呢", "?"))):
        return finish(prior["reply"], draft)
    if draft.get("target") == "reminder" and len(tasks) == 1:
        title, stamp = tasks[0]
        return service.finish_turn(
            turn["id"], text=f"已设置，{datetime.fromisoformat(stamp):%m月%d日 %H:%M} 提醒你「{title}」。",
            reminder=dict(state="created", subtype="reminder", title=title, remind_at=stamp, timezone=draft["timezone"]),
            reminder_draft_id=prior["id"], metadata=_ROUTE,
        )
    return _save(service, turn, tasks, prior["id"])


def _clause(chunk):
    chunk = chunk.strip(_SEPARATORS).removeprefix("钟").lstrip(_SEPARATORS)
    deadline = _DEADLINE.match(chunk)
    if deadline:
        chunk = chunk[deadline.end():].strip(_SEPARATORS)
    chunk, marked = _START.subn("", chunk)
    title = re.sub(r"^(?:我(?:还)?(?:需要|要|得|必须|打算|会)|需要)", "", chunk).strip()
    return title, bool(deadline), bool(marked)


def answer_if_requested(service, turn, text, timezone_name):
    """Only a direct request can turn a narrative into a schedule."""
    words = unicodedata.normalize("NFKC", text).strip().rstrip("。!").strip()
    if words in _APPROVE | _DECLINE or _FOLLOWUP.fullmatch(words):
        return _continue(service, turn, words)
    if plan := personal_plan(words):
        return _offer(service, turn, plan, timezone_name)
    if "提醒我" not in words or "待办" in words:
        return None
    end = _END.search(words)
    body = words[:end.start()].rstrip(_SEPARATORS) if end else words
    body = re.sub(r"(明早|明晚|今晚|今早)(?=[\d零〇一二两三四五六七八九十])", lambda m: expand_day(m[0]), body)
    clocks = list(WHEN.finditer(body))
    if not clocks:
        if end and body and re.match(rf"^我?(?:{DAY}|{PERIOD})", body) and not _UNSAFE.search(words) and not RELATIVE.search(body):
            return _ask(service, turn, "要我几点提醒你？")
        return None
    head = POLITE.sub("", body[:clocks[0].start()].strip())
    leading = bool(_START.match(head))
    if _START.sub("", head).strip() not in ("", "我", "在"):
        if end and re.match(rf"^我?(?:{DAY}|{PERIOD})", head) and not _UNSAFE.search(head):
            return _ask(service, turn, "请先说每件事的时间，再说内容。")
        return None
    # Keep the existing parser for “明早九点提醒我”, edits, alarms and simple commands.
    tail = body[clocks[0].end():].strip(_SEPARATORS)
    _, first_deadline, first_marked = _clause(tail)
    if len(clocks) == 1:
        if end and tail in ("", "钟", "的时候", "时候", "时"):
            return None
        if not end and not first_deadline:
            return None
    if not end and not leading and not first_marked:
        return None
    if _UNSAFE.search(words) or len(clocks) > 10 or RELATIVE.search(body):
        return _ask(service, turn, "我不确定哪些时间需要提醒。")
    zone = local_zone(timezone_name)
    if zone is None:
        return _ask(service, turn, "请检查设备时区。")
    now = datetime.fromisoformat(turn["created_at"]).astimezone(zone)
    day = None
    proposal = False
    tasks = []
    for i, clock in enumerate(clocks):
        chunk = body[clock.end():clocks[i + 1].start() if i + 1 < len(clocks) else None]
        if i + 1 < len(clocks):
            boundary = _BOUNDARY.search(chunk)
            if not boundary:
                # "九点提醒我买下午三点的车票" has one action and a time in its object.
                if not end and not first_deadline and words.count("提醒我") == 1 and len(clocks) == 2:
                    return None
                return _ask(service, turn, "请把不同时间的安排分开说。")
            chunk = chunk[:boundary.start()]
        title, deadline, marked = _clause(chunk)
        if not end and not leading and not marked:
            return _ask(service, turn, "是每件事都要提醒吗？")
        if (title in REFERENCE or len(title) > 160 or re.search(r"提醒我|然后|[,、;。!\n]|还有|另外", title)
                or title.startswith(("不", "别", "还是", "或"))):
            return _ask(service, turn, f"第 {i+1} 项要提醒你做什么？")
        if len(clocks) == 1 and not deadline:
            return finish_chat_reminder(service, {**turn, "text": clock[0] + "提醒我" + title}, timezone_name)
        # Share the calendar day, never the period of day, with the next clause.
        date = clock["day"] or day or ""
        period = clock["period"] or ""
        if deadline and not period and not clock["digital"] and 1 <= number(clock["h"]) <= 12:
            period = "上午" if number(clock["h"]) < 12 else "中午"
        moment, error = resolve_time(date + period + body[clock.start("h"):clock.end()], now)
        if error:
            return _ask(service, turn, f"第 {i+1} 项，{error}")
        day = moment.date().isoformat()
        if deadline:
            # A deadline isn't an alarm time. Offer a lead, never silently install it.
            proposal = True
            title = f"{moment:%H:%M} 前{title}"
            moment = (moment.astimezone(timezone.utc) - timedelta(minutes=30)).astimezone(zone)
            if moment <= now or moment.date().isoformat() != day or len(title) > 160:
                return _ask(service, turn, f"第 {i+1} 项想提前到几点提醒？")
        entry = (title, moment.isoformat())
        if entry in tasks:
            return _ask(service, turn, f"「{title}」出现了两次。")
        tasks.append(entry)
    tasks.sort(key=lambda pair: datetime.fromisoformat(pair[1]))
    if not proposal:
        return _save(service, turn, tasks)
    lines = [f"{datetime.fromisoformat(stamp):%m月%d日 %H:%M}　{title}" for title, stamp in tasks]
    reply = "我建议在截止前 30 分钟提醒你，其他安排按原时间提醒。\n" + "\n".join(lines)
    reply += "\n还没设置。回复「确认」一起设置，或重新告诉我时间。"
    return service.finish_turn(turn["id"], text=reply, metadata=_ROUTE,
                               reminder={"state": "pending", "subtype": "schedule", "schedule": tasks,
                                         "timezone": zone.key})
