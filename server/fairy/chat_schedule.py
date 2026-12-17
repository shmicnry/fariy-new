"""Owner reminder proposals, confirmations and multi-clause schedules."""
import re
import unicodedata
from datetime import datetime, timedelta, timezone

from . import expression as feedback_text
from .card_intent import DEPARTURES, personal_plan
from .chat_reminders import (
    DAY, MOVE, NUM, PERIOD, POLITE, REFERENCE, RELATIVE, WHEN, check_time, clarification_options,
    clarify_time, declines_draft, edit_expression, expand_day, finish_chat_reminder, local_zone, number, previous_turn, reminder_gap,
)

_ROUTE = {"provider": "reminders", "cloud_used": False}
_DECLINED = "好，这次不设置提醒。"
_SAVED = ("created", "rescheduled", "linked")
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
_SEPARATORS = " ,、;。!\n"
_FOLLOWUP = re.compile(
    r"(?:你(?:不应该|不该|是不是应该|(?:咋|怎么|为什么|为啥)(?:还)?没(?:有)?|不是应该)|(?:请|麻烦你?)?)"
    r"(?:给我|帮我)(?:建|创建|加|添加|设|设置)(?:一?[个条])?(?:定时)?提醒(?:吗|么|呢|吧|呀)?[?]?"
)
_LEAD = re.compile(
    rf"(?:那就|那|请|帮我)?(?:改[为成到])?提前(?:半个?小时|一刻钟|(?P<n>{NUM})(?P<unit>分钟|个?小时))"
    r"(?:提醒我(?:一下)?)?(?:吧|就好|即可)?"
)
_ITEM = re.compile(rf"(?:把)?第({NUM})[项件个条](改[到成为].+|取消)|取消第({NUM})[项件个条]")
_WITHDRAW = re.compile(
    r"[,、;。!\n]\s*(?:不过|但是|但)?(?:算了[,、 ]*)?(?:还是|先|暂时)?"
    r"(?:算了|取消(?:这次提醒)?|(?:别|不要|不用|不必|不需要|无需)(?:再|帮我|给我)?"
    r"(?:提醒我?|设(?:置)?(?:提醒)?|叫我|通知我)?)(?:了|吧|啦)?$"
)


def _proposal(title, event, due, zone, *, lead=None, choices=None):
    # A lead time belongs to the event, not to the previous reminder time.
    label = f"{event:%H:%M} {title}" if lead else title
    draft = dict(state="pending", subtype="schedule", target="reminder", inferred=True,
                 title=title, event_at=event.isoformat(), timezone=zone.key, schedule=[[label, due.isoformat()]])
    if not lead:
        return f"要我在 {due:%m月%d日 %H:%M} 提醒你「{title}」吗？还没设置，回复「确认」即可。", draft
    when = due.strftime("%H:%M" if event.date() == due.date() else "%m月%d日 %H:%M")
    reply = (f"{event:%m月%d日 %H:%M}「{title}」，要我提前 {lead} 分钟，在 {when} 提醒你吗？"
             "还没设置，回复「好的」即可。")
    if choices:
        draft.update(subtype="reminder", options=choices["options"], expression=choices["expression"])
        reply += "想在出发时提醒，也可以直接选 " + " 或 ".join(option[11:] for option in draft["options"]) + "。"
    return reply, draft


def _earlier(event, minutes, zone):
    return (event.astimezone(timezone.utc) - timedelta(minutes=minutes)).astimezone(zone)


def _advance(title, event, now, lead, choices=None):
    if lead["n"]:
        minutes = number(lead["n"]) * (1 if lead["unit"] == "分钟" else 60)
    else:
        minutes = 15 if "一刻钟" in lead[0] else 30
    if minutes <= 0 or len(title) > 154:
        return "请直接告诉我想改到几点。还没设置提醒。", {"state": "needs_clarification"}
    due = _earlier(event, minutes, event.tzinfo)
    if due <= now:
        return "提前后的时间已过，还没设置提醒。请重新告诉我时间。", {"state": "cancelled"}
    return _proposal(title, event, due, event.tzinfo, lead=minutes, choices=choices)


def _offer(service, turn, plan, timezone_name, lead=None):
    title, clock = plan
    zone = local_zone(timezone_name)
    if not zone:
        return _ask(service, turn, feedback_text.ZONE)
    now = datetime.fromisoformat(turn["created_at"]).astimezone(zone)
    due, error = check_time(clock[0], now)
    if due:
        reply, draft = _advance(title, due, now, lead) if lead else _proposal(title, due, due, zone)
    else:
        options = clarification_options(clock[0], now)
        if not options:
            return service.finish_turn(turn["id"], text=error, metadata=_ROUTE,
                                       reminder={"state": "needs_clarification"})
        draft = dict(state="pending", subtype="reminder", timezone=zone.key, title=title, options=options,
                     expression=_anchored(clock, options))
        reply = _choices(title, options)
        event = datetime.fromisoformat(options[0]).replace(tzinfo=zone)
        if len(options) == 2 and title.startswith(DEPARTURES) and 6 <= event.hour < 12:
            early = _earlier(event, 30, zone)
            if lead:
                reply, draft = _advance(title, event, now, lead, draft)
            elif early > now and len(title) <= 154:
                reply, draft = _proposal(title, event, early, zone, lead=30, choices=draft)
        elif lead:
            return _ask(service, turn, "原定时间（24 小时制）")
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


def _receipt(draft, *, previous=False):
    when = datetime.fromisoformat(draft["remind_at"])
    title = draft["title"]
    if draft.get("event_at") and draft.get("event_title"):
        event = datetime.fromisoformat(draft["event_at"])
        if event.date() != when.date():
            title = f"{event:%m月%d日 %H:%M} {draft['event_title']}"
    notice = f"{when:%m月%d日 %H:%M} 提醒你「{title}」。"
    if previous:
        return "上一条回执是 " + notice + "这次没有重复创建。"
    return ("已改为 " if draft["state"] == "rescheduled" else "已设置，") + notice


def _without_proposal(service, turn, draft):
    saved = (draft.get("state") in _SAVED and draft.get("card_id")
             and draft.get("remind_at") and draft.get("title"))
    text = _receipt(draft, previous=True) if saved else feedback_text.SCHEDULE
    return service.finish_turn(turn["id"], text=text, metadata=_ROUTE)


def _ask(service, turn, need, item=None):
    return service.finish_turn(turn["id"], text=feedback_text.batch_gap("这组提醒", need, item),
                               reminder={"state": "needs_clarification"}, metadata=_ROUTE)


def _task_list(tasks):
    return "\n".join(f"{n}. {datetime.fromisoformat(stamp):%m月%d日 %H:%M}　{title}"
                     for n, (title, stamp) in enumerate(tasks, 1))


def _save(service, turn, tasks, draft_id=None):
    return service.finish_turn(turn["id"], text="已设置，到点我会在这里提醒你。\n" + _task_list(tasks),
                               todo_batch=tasks, reminder_draft_id=draft_id, metadata=_ROUTE)


def _revise_group(draft, now, item, move):
    # Keep the displayed order stable so successive ordinal edits refer to the same items.
    tasks = list(draft["schedule"])
    index = number(item[1] or item[3]) - 1 if item else (0 if len(tasks) == 1 else -1)
    message = "已调整这份计划。"
    if not 0 <= index < len(tasks):
        message = f"一共 {len(tasks)} 项，想改第几项？"
    elif item and (item[3] or item[2] == "取消"):
        tasks.pop(index)
        if not tasks:
            return "好，已取消这次计划。", {"state": "cancelled"}
    else:
        if item:
            move = MOVE.fullmatch(item[2])
        title, stamp = tasks[index]
        expression = edit_expression(expand_day(move[1]), datetime.fromisoformat(stamp))
        due, error = check_time(expression or "", now.astimezone(local_zone(draft["timezone"])))
        if error:
            message = f"第 {index+1} 项还没调整。请{error.step()}。"
        elif any(i != index and t == title and datetime.fromisoformat(s) == due for i, (t, s) in enumerate(tasks)):
            message = "这会造成重复，先保留原计划。"
        else:
            tasks[index] = [title, due.isoformat()]
    return f"{message}\n{_task_list(tasks)}\n还没设置。回复「确认」一起设置。", {**draft, "schedule": tasks}


def _revise(draft, now, move, lead):
    zone = local_zone(draft["timezone"])
    if draft.get("schedule"):
        task, stamp = draft["schedule"][0]
        title = draft.get("title", task)
        event = datetime.fromisoformat(draft.get("event_at", stamp)).astimezone(zone)
    else:
        # An unresolved am/pm choice still supplies a calendar date for edits.
        title = draft["title"]
        event = datetime.fromisoformat(draft["options"][0]).replace(tzinfo=zone)
    if lead:
        return _advance(title, event, now, lead, draft if draft.get("options") else None)
    expression = edit_expression(expand_day(move[1]), event)
    due, reason = check_time(expression or "", now.astimezone(zone))
    if due:
        return _proposal(title, due, due, zone)
    options = clarification_options(expression or "", now.astimezone(zone))
    if options:
        return _choices(title, options), dict(state="pending", subtype="reminder", timezone=zone.key, title=title,
                                              options=options, expression=_anchored(WHEN.fullmatch(expression), options))
    return reason, {"state": "needs_clarification"}


def _link(service, turn, prior, text, **route):
    receipt = prior["reminder"]
    fields = ("card_id", "card_revision", "title", "subtype", "timezone", "remind_at",
              "event_at", "event_title", "wake_up")
    linked = {key: receipt[key] for key in fields if key in receipt}
    return service.finish_turn(turn["id"], text=text, reminder={**linked, "state": "linked"},
        metadata={**_ROUTE, **route},
        snapshot={prior["id"]: prior["revision"], receipt["card_id"]: receipt["card_revision"]})


def _event_move(service, turn, prior, draft, move):
    # Only an explicitly linked event may carry the offset forward. A bare time
    # after “改到” edits the alarm itself, breaking this linkage.
    event_word = next((word for word in DEPARTURES if move[1].endswith(word)), None)
    if not event_word or not (clock := WHEN.fullmatch(expand_day(move[1].removesuffix(event_word)))):
        return
    alarm = datetime.fromisoformat(draft["remind_at"])
    if not draft.get("event_at"):
        if draft["title"].startswith(DEPARTURES):
            return _link(service, turn, prior, f"原提醒固定在 {alarm:%H:%M}，未改动。")
        return
    zone = local_zone(draft["timezone"])
    event = datetime.fromisoformat(draft["event_at"])
    now = datetime.fromisoformat(turn["created_at"]).astimezone(zone)
    expression = edit_expression(clock[0], event)
    if not clock["period"] and not clock["digital"] and 1 <= number(clock["h"]) < 12:
        part = "上午" if event.hour < 12 else "下午"
        expression = (clock["day"] or event.date().isoformat()) + part + clock[0][clock.start("h"):]
    revised, gap = check_time(expression, now)
    if revised:
        lead = int((event - alarm).total_seconds() / 60)
        due = _earlier(revised, lead, zone)
        if due > now:
            title = f"{revised:%H:%M} {draft['event_title']}"
            update = dict(state="rescheduled", subtype="reminder", edit=prior["id"], title=title,
                          event_title=draft["event_title"], event_at=revised.isoformat(),
                          remind_at=due.isoformat(), timezone=zone.key)
            return service.finish_turn(turn["id"], reminder=update, metadata=_ROUTE, text=_receipt(update))
    return service.finish_turn(turn["id"], metadata=_ROUTE, text=feedback_text.Gap(
        "unchanged", "提醒", gap.fields if gap else ("未来的提醒时间",)))


def _continue(service, turn, phrase, *, move=None, lead=None, item=None, period=None):
    # A reply to a just-delivered card must not confirm an older proposal.
    prior = previous_turn(service, turn, skip_deliveries=False)
    draft = (prior or {}).get("reminder") or {}
    followup = bool(_FOLLOWUP.fullmatch(phrase))
    schedule = draft.get("subtype") == "schedule"
    choices = draft.get("subtype") == "reminder" and draft.get("options")
    if (move and draft.get("state") in _SAVED
            and draft.get("subtype") == "reminder" and draft.get("card_id") and draft.get("remind_at")):
        return _event_move(service, turn, prior, draft, move)
    if draft.get("state") != "pending" or not (schedule or choices):
        return _without_proposal(service, turn, draft) if followup else None

    def finish(text, reminder):
        if reminder.get("state") == "pending":
            reminder = {**reminder, "proposal_ids": [*draft.get("proposal_ids", []), prior["id"]]}
        return service.finish_turn(turn["id"], text=text, reminder=reminder,
                                   reminder_draft_id=prior["id"], metadata=_ROUTE)

    if declines_draft(phrase):
        return finish(_DECLINED, {"state": "cancelled"})
    now = datetime.fromisoformat(turn["created_at"])
    if period:
        if not (choices and draft.get("inferred") and draft.get("target") == "reminder"):
            return
        zone = local_zone(draft["timezone"])
        event, error = check_time(clarify_time(draft["expression"], period), now.astimezone(zone))
        if error:
            return finish(error, draft)
        if event.strftime("%Y-%m-%d %H:%M") not in choices:
            return finish(_choices(draft["title"], choices), draft)
        text, revised = _advance(draft["title"], event, now, lead)
        if not revised.get("schedule") or "提醒我" not in phrase:
            return finish(text, revised)
        return _confirm_one(service, turn, prior, revised)
    if move or lead or item:
        if schedule and draft.get("target") != "reminder" and not lead:
            return finish(*_revise_group(draft, now, item, move))
        if draft.get("target") == "reminder" and not item:
            return finish(*_revise(draft, now, move, lead))
        if (choices and move and not (draft.get("edit_target") or draft.get("wake_up") or draft.get("suggested_source"))
                and len({option[:10] for option in choices}) == 1):
            return finish(*_revise(draft, now, move, None))
        return None
    if choices:
        expired = False
        if draft.get("schedule"):
            expired = datetime.fromisoformat(draft["schedule"][0][1]) <= now
            if not expired and followup:
                return finish(prior["reply"], draft)
            if not expired and phrase in _APPROVE:
                return _confirm_one(service, turn, prior, draft)
        local = now.astimezone(local_zone(draft["timezone"])).strftime("%Y-%m-%d %H:%M")
        options = [stamp for stamp in choices if stamp > local]
        if not options:
            return finish("提醒时间已过，还没设置。请重新告诉我时间。", {"state": "cancelled"})
        expression = _anchored(WHEN.fullmatch(draft["expression"]), options)
        if expired:
            draft = {k: v for k, v in draft.items() if k not in ("schedule", "target", "inferred", "event_at")}
        reason = "建议的提前提醒时间已过。" if expired else ""
        return finish(reason + _choices(draft["title"], options), {**draft, "options": options, "expression": expression})
    tasks = draft["schedule"]
    if any(datetime.fromisoformat(stamp) <= now for _, stamp in tasks):
        return finish("有一项的提醒时间已过，整组都还没设置。请重新告诉我时间。", {"state": "cancelled"})
    # A question cannot confirm a proposal, nor can a singular request approve a batch.
    if followup and (not draft.get("inferred") or phrase.startswith("你") or phrase.endswith(("吗", "么", "呢", "?"))):
        return finish(prior["reply"], draft)
    if draft.get("target") == "reminder" and len(tasks) == 1:
        return _confirm_one(service, turn, prior, draft)
    return _save(service, turn, tasks, prior["id"])


def _confirm_one(service, turn, prior, draft):
    title, stamp = draft["schedule"][0]
    linked = {}
    if draft.get("event_at") and draft["event_at"] != stamp and draft["title"].startswith(DEPARTURES):
        linked = dict(event_at=draft["event_at"], event_title=draft["title"])
    saved = dict(state="created", subtype="reminder", title=title, remind_at=stamp, timezone=draft["timezone"], **linked)
    return service.finish_turn(turn["id"], text=_receipt(saved), reminder=saved,
                               reminder_draft_id=prior["id"], metadata=_ROUTE)


def _clause(chunk):
    chunk = chunk.strip(_SEPARATORS).removeprefix("钟").lstrip(_SEPARATORS)
    deadline = _DEADLINE.match(chunk)
    if deadline:
        chunk = chunk[deadline.end():].strip(_SEPARATORS)
    chunk, marked = _START.subn("", chunk)
    title = re.sub(r"^(?:我(?:还)?(?:需要|要|得|必须|打算|会)|需要)", "", chunk).strip()
    return title, bool(deadline), bool(marked)


def _words(text):
    return unicodedata.normalize("NFKC", text).strip().rstrip("。!").strip()


def call_plan(service, turn, text, timezone_name):
    """Allow a single owner call to continue an event, never a batch or a chat draft."""
    words = _words(text)
    if words in ("转到聊天继续", "回到聊天继续"):
        prior = previous_turn(service, turn) or {}
        receipt = prior.get("reminder") or {}
        if (receipt.get("state") in _SAVED and receipt.get("subtype") == "reminder"
                and receipt.get("card_id") and receipt.get("card_revision")):
            return _link(service, turn, prior, "可以在原话题继续修改这条提醒。", handoff_card=True)
        return service.finish_turn(turn["id"], text=feedback_text.Gap("unverified", "可交接的提醒回执"), metadata=_ROUTE)
    return _single(service, turn, words, timezone_name)


def _single(service, turn, words, timezone_name):
    if words in _APPROVE or declines_draft(words) or _FOLLOWUP.fullmatch(words):
        return _continue(service, turn, words)
    lead = _LEAD.fullmatch(words)
    item = None if turn.get("call_only") else _ITEM.fullmatch(words)
    move = MOVE.fullmatch(words) if not lead else None
    if lead or move or item:
        return _continue(service, turn, words, lead=lead, move=move, item=item)
    if "提前" in words:
        if period := re.fullmatch(rf"是?({PERIOD})[, ]*(提前.+)", words):
            if lead := _LEAD.fullmatch(period[2]):
                return _continue(service, turn, words, lead=lead, period=period[1])
        prefix, _, suffix = words.rpartition(",")
        if (lead := _LEAD.fullmatch(suffix.strip())) and (plan := personal_plan(prefix.strip())):
            return _offer(service, turn, plan, timezone_name, lead)
    if plan := personal_plan(words):
        return _offer(service, turn, plan, timezone_name)


def answer_if_requested(service, turn, text, timezone_name):
    """Only a direct request can turn a narrative into a schedule."""
    words = _words(text)
    if result := _single(service, turn, words, timezone_name):
        return result
    # End the request before a trailing retraction can become part of the
    # card title. Negative task content like 提醒我别忘了带伞 is still valid.
    withdrawal = _WITHDRAW.search(words)
    if withdrawal and "提醒我" in words[:withdrawal.start()] and not re.search(
            r"翻译|举例|他说|她说|转述|假设|如果|[「“]", words):
        return service.finish_turn(turn["id"], text=_DECLINED,
                                   reminder={"state": "cancelled"}, metadata=_ROUTE)
    if "提醒我" not in words or "待办" in words:
        return None
    end = _END.search(words)
    body = words[:end.start()].rstrip(_SEPARATORS) if end else words
    body = re.sub(r"(明早|明晚|今晚|今早)(?=[\d零〇一二两三四五六七八九十])", lambda m: expand_day(m[0]), body)
    clocks = list(WHEN.finditer(body))
    if not clocks:
        if end and body and re.match(rf"^我?(?:{DAY}|{PERIOD})", body) and not _UNSAFE.search(words) and not RELATIVE.search(body):
            return service.finish_turn(turn["id"], text=reminder_gap(words), metadata=_ROUTE,
                                       reminder={"state": "needs_clarification"})
        return None
    head = POLITE.sub("", body[:clocks[0].start()].strip())
    leading = bool(_START.match(head))
    if _START.sub("", head).strip() not in ("", "我", "在"):
        if end and re.match(rf"^我?(?:{DAY}|{PERIOD})", head) and not _UNSAFE.search(head):
            return _ask(service, turn, "各事项对应的时间")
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
        return _ask(service, turn, "需要提醒的事项和对应时间")
    zone = local_zone(timezone_name)
    if zone is None:
        return _ask(service, turn, feedback_text.ZONE)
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
                return _ask(service, turn, "每个时间对应的事项")
            chunk = chunk[:boundary.start()]
        title, deadline, marked = _clause(chunk)
        if not end and not leading and not marked:
            return _ask(service, turn, "是否需要提醒", i + 1)
        if (title in REFERENCE or len(title) > 160 or re.search(r"提醒我|然后|[,、;。!\n]|还有|另外", title)
                or title.startswith(("不", "别", "还是", "或"))):
            return _ask(service, turn, "提醒内容", i + 1)
        if len(clocks) == 1 and not deadline:
            return finish_chat_reminder(service, {**turn, "text": clock[0] + "提醒我" + title}, timezone_name)
        # Share the calendar day, never the period of day, with the next clause.
        date = clock["day"] or day or ""
        period = clock["period"] or ""
        if deadline and not period and not clock["digital"] and 1 <= number(clock["h"]) <= 12:
            period = "上午" if number(clock["h"]) < 12 else "中午"
        moment, error = check_time(date + period + body[clock.start("h"):clock.end()], now)
        if error:
            return _ask(service, turn, error, i + 1)
        day = moment.date().isoformat()
        if deadline:
            # A deadline isn't an alarm time. Offer a lead, never silently install it.
            proposal = True
            title = f"{moment:%H:%M} 前{title}"
            moment = _earlier(moment, 30, zone)
            if moment <= now or moment.date().isoformat() != day or len(title) > 160:
                return _ask(service, turn, "提前提醒的时间", i + 1)
        entry = (title, moment.isoformat())
        if entry in tasks:
            return _ask(service, turn, "去重后的安排", i + 1)
        tasks.append(entry)
    tasks.sort(key=lambda pair: datetime.fromisoformat(pair[1]))
    if not proposal:
        return _save(service, turn, tasks)
    reply = "我建议在截止前 30 分钟提醒你，其他安排按原时间提醒。\n" + _task_list(tasks)
    reply += "\n还没设置。回复「确认」一起设置，或重新告诉我时间。"
    return service.finish_turn(turn["id"], text=reply, metadata=_ROUTE,
                               reminder={"state": "pending", "subtype": "schedule", "schedule": tasks,
                                         "timezone": zone.key})
