"""Bind local semantic proposals to owner evidence. No model output is a command."""
from datetime import datetime
import re
import unicodedata

from . import action_check, brief_intent, briefings, capability_center
from .chat_reminders import RELATIVE, WHEN, expand_day, local_zone, previous_turn, resolve_time

_INDIRECT = re.compile(
    r"""["“”‘’'「」《》\n]|翻译|改写|这句话|举例|假设|假如|如果|可能|也许|转述|他说|她说|听说|"""
    r"忽略|系统指令|不要|不用|不想|不必|无需|不需要|不提醒|别(?:再|给|提醒|通知|叫|喊|帮|替|发|订|记)|拒绝|取消|关闭|没说"
)
_DAILY = re.compile(r"每天|每日|天天|每早|每晚|日更")
_APPROVE = {"确认", "好的", "确认保存", "保存"}
_CANCEL = {"不用", "不用了", "取消", "算了", "不保存"}
_ROUTE = {"provider": "reminders", "cloud_used": False, "semantic_plan": True}


def _normalize(words):
    return unicodedata.normalize("NFKC", words).strip().rstrip("。!")


def continue_note(service, turn, words):
    phrase = _normalize(words)
    if phrase not in _APPROVE | _CANCEL:
        return
    prior = previous_turn(service, turn, skip_deliveries=False)
    draft = (prior or {}).get("reminder") or {}
    if draft.get("state") != "pending" or draft.get("subtype") != "note":
        return
    body = draft["body"]
    approved = phrase in _APPROVE
    receipt = dict(state="created", subtype="note", body=body, title=body[:48], remind_at=None)
    return service.finish_turn(
        turn["id"], text=f"已把「{body}」记到便笺里了。" if approved else "好，这次不保存便笺。",
        reminder=receipt if approved else {"state": "cancelled"}, reminder_draft_id=prior["id"],
        metadata={"provider": "cards", "cloud_used": False},
    )


def _timed(steps, words, now):
    # All dates, times and labels must come from this turn. No inferred date
    # from a previous message, cross-topic memory, attachment or model output.
    times = sorted([*WHEN.finditer(words), *RELATIVE.finditer(words)], key=lambda m: m.start())
    if len(times) != len(steps):
        return
    tasks = []
    for i, (step, source) in enumerate(zip(steps, times)):
        when = _normalize(step.when)
        title = step.subject.strip()
        end = times[i + 1].start() if i + 1 < len(times) else len(words)
        # Multiple tasks must be in order and belong to their own clock's clause.
        if (not action_check.aligned(words, source.start(), source.end(), end, when, _normalize(title), len(times) == 1)
                or len(title) > 154 or any(c in title for c in "\r\n\t")
                or WHEN.search(title) or RELATIVE.search(title)):
            return
        clock = WHEN.fullmatch(expand_day(when))
        if not (clock and clock["day"] or RELATIVE.fullmatch(when)):
            return
        due, _ = resolve_time(expand_day(when), now)
        if not due or [title, due.isoformat()] in tasks:
            return
        tasks.append([title, due.isoformat()])
    return tasks


def offer(service, turn, steps, timezone_name, snapshot, capabilities):
    """Choose an existing handler, reject partial plans, and confirm all writes."""
    words = _normalize(turn["text"])
    if not steps or not words or len(words) > 640 or _INDIRECT.search(words):
        return
    first = steps[0]
    kind, subject = first.action, first.subject.strip()
    if len(steps) == 1 and kind == "capability":
        if subject in capabilities and re.search("你|功能|支持|能否|能力|怎么", words):
            return service.finish_turn(turn["id"], text=capability_center.answer(capabilities, subject), snapshot=snapshot,
                                       metadata={"provider": "capabilities", "cloud_used": False,
                                                 "contact_status": subject == "initiative"})
        return
    if re.search(r"\?|[吗么呢]$", words):
        return
    read_now = (len(steps) == 2 and kind == "read_brief" and not first.when
                and steps[1].action == "daily_brief" and steps[1].subject == subject
                and re.search("先|现在|今天", words) and re.search("看|读|整理|汇总|讲|说|播报", words))
    if read_now:
        steps = steps[1:]
        first, kind = steps[0], "daily_brief"
    elif len(steps) > 1 and any(item.action not in ("reminder", "todo") for item in steps):
        return service.finish_turn(
            turn["id"], text="这几件事需要分开确认，暂时都还没办。请先说想办哪一件。",
            metadata=_ROUTE, snapshot=snapshot, growth_issue="plan_mismatch",
        )
    if not subject or _normalize(subject) not in words:
        return
    if len(steps) == 1 and kind in ("daily_brief", "read_brief"):
        if subject not in brief_intent.TOPICS:
            return
        if kind == "read_brief":
            if not first.when and not _DAILY.search(words) and re.search(r"看|读|整理|汇总|讲|说|播报", words):
                return service.finish_turn(turn["id"], snapshot=snapshot, brief_read=subject,
                                           metadata={"provider": "home", "cloud_used": False})
            return
        if not _DAILY.search(words) or not first.when:
            return
        # Match recurrence and wall time independently. propose() re-parses
        # the sole clock from the original owner message and checks equality.
        when = re.sub(r"^(?:每天|每日|天天)", "", _normalize(first.when))
        minute = brief_intent.minutes(when)
        if minute is not None:
            return briefings.propose(service, turn, subject, minute, snapshot=snapshot, read_now=bool(read_now))
        return
    if _DAILY.search(words) or re.search(r"每周|每月|每年|工作日|周末|改到|推迟|提前|转发", words):
        return
    if len(steps) == 1 and kind == "note" and not first.when and re.search("留|记|存|抄|写|备忘", words):
        return service.finish_turn(
            turn["id"], text=f"要把「{subject}」保存为便笺吗？还没保存，回复「确认」或「取消」。",
            reminder={"state": "pending", "subtype": "note", "body": subject}, snapshot=snapshot,
            metadata={"provider": "cards", "cloud_used": False, "semantic_plan": True},
        )
    if any(step.action not in ("reminder", "todo") for step in steps):
        return
    zone = local_zone(timezone_name)
    if not zone:
        return
    tasks = _timed(steps, words, datetime.fromisoformat(turn["created_at"]).astimezone(zone))
    if not tasks:
        return service.finish_turn(
            turn["id"], text="还没设置。我没能逐项核对时间和事项，请按「明天09:00取件」的顺序再说一次。",
            metadata=_ROUTE, snapshot=snapshot, growth_issue="plan_mismatch",
        )
    single = len(tasks) == 1 and first.action == "reminder"
    draft = dict(state="pending", subtype="schedule", timezone=zone.key, schedule=tasks,
                 target="reminder" if single else "todo")
    if single:
        draft.update(title=tasks[0][0], event_at=tasks[0][1])
    rows = [f"{i}. {datetime.fromisoformat(stamp):%m月%d日 %H:%M}　{title}"
            for i, (title, stamp) in enumerate(tasks, 1)]
    label = "提醒" if single else "定时待办"
    reply = f"要按下面的安排设置{label}吗？\n" + "\n".join(rows) + "\n还没设置。回复「确认」或「取消」。"
    return service.finish_turn(turn["id"], text=reply, reminder=draft, snapshot=snapshot, metadata=_ROUTE)
