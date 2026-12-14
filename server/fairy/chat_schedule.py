"""Explicit owner requests with a final “提醒我” or multiple timed clauses."""
import re
import unicodedata
from datetime import datetime, timedelta, timezone

from .chat_reminders import (
    CANCEL, DAY, PERIOD, POLITE, REFERENCE, RELATIVE, WHEN,
    expand_day, finish_chat_reminder, local_zone, number, previous_turn, resolve_time,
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
    if draft.get("state") != "pending" or draft.get("subtype") != "schedule":
        return None
    tasks = draft["schedule"]
    expired = any(datetime.fromisoformat(stamp) <= datetime.fromisoformat(turn["created_at"]) for _, stamp in tasks)
    if phrase in _DECLINE or expired:
        reply = "有一项的提醒时间已过，整组都还没设置。请重新告诉我时间。" if expired else "好，这次不设置提醒。"
        return service.finish_turn(turn["id"], text=reply, reminder={"state": "cancelled"},
                                   reminder_draft_id=prior["id"], metadata=_ROUTE)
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
    if words in _APPROVE | _DECLINE:
        return _continue(service, turn, words)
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
