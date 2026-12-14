"""Local planning and progress checks. Only the scheduling worker sends due cards."""

import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from . import initiative as contact
from .card_schedule import aware_time
from .reminder_delivery import _chat_origins, _destination
from .service import Service
from .store import Record
from .todo_groups import LIMIT, receipt


_IMPORTANT = re.compile(r"^(?:【(?:紧急|重要|优先)】|(?:紧急|重要|优先|务必|必须|一定要))|截止|最后期限")
_SPACE = timedelta(minutes=30)
_WAIT = timedelta(hours=2)


@dataclass(frozen=True)
class _Task:
    due: datetime
    card: Record
    refs: list[str]
    important: bool = False


def _delivery(s, data, card, sid, suppressed):
    """Only a still-visible delivery authorizes a later progress question."""
    key = data.get("due_turn_id")
    if not key or key in suppressed:
        return None
    row = s.get(Record, key)
    if not row or row.kind != "turn" or row.scope != "owner" or row.status != "completed":
        return None
    turn = json.loads(row.payload)
    if (turn.get("session_id") == sid and turn.get("hidden_roles") == ["user"]
            and (turn.get("model_route") or {}).get("provider") == "reminder_due"
            and card.id in turn.get("source_ids", []) and Service(None).source_eligible(row)):
        return key
    return None


def _today(s, current, today):
    # Allow for cross-midnight offsets before resolving the actual local calendar day.
    date = contact.DATA["remind_at"].astext
    query = contact._records("card", Record.status == "active", contact.DATA["subtype"].astext == "todo",
                             contact.DATA["todo_reminder"].astext == "true",
                             date >= (today - timedelta(days=1)).isoformat(),
                             date < (today + timedelta(days=2)).isoformat())
    rows = []
    for card in s.scalars(query.order_by(Record.created_at, Record.id)):
        data = json.loads(card.payload)
        due = aware_time(data.get("remind_at"))
        if not due or due.astimezone(contact.ZONE).date() != today:
            continue
        sent = aware_time(data.get("reminded_at"))
        if (sent and current - sent < _SPACE) or (not sent and abs(due - current) < _SPACE):
            return []  # Never compete with a requested reminder.
        if data.get("reminded_at") and not sent:
            continue  # A malformed timestamp is not permission to send another reminder.
        if (sent and (current - sent < _WAIT or due > current)) or (not sent and due <= current):
            continue
        if not contact._private(data) and contact.safe_topic_query(data.get("title")):
            rows.append((due, card, data))
    return sorted(rows, key=lambda row: row[0])


def suggest(s, current, owner, suppressed):
    local = current.astimezone(contact.ZONE)
    today = local.date()
    last = aware_time(owner.created_at)
    if not last or current - last < _SPACE:
        return None
    plan_key, check_key = f"todo_plan:{today}", f"todo_followup:{today}"
    plan = 8 <= local.hour < 12 and contact._unused(s, plan_key)
    rows = _today(s, current, today)
    if not rows:
        return None
    attempts = contact._records("initiative_attempt", contact.DATA["key"].astext == check_key)
    checked = {key for attempt in s.scalars(attempts) for key in json.loads(attempt.payload).get("todo_ids", [])}
    rows = [(due, card, data) for due, card, data in rows
            if (plan and due > current) or (due <= current and card.id not in checked)]
    if not rows:
        return None
    sid = json.loads(owner.payload).get("session_id") or "legacy"
    origins = _chat_origins(s, [card.id for _, card, _ in rows])
    upcoming, waiting = [], []
    service = Service(None)
    for due, card, data in rows:
        original = origins[card.id]
        target = _destination(service, s, card, data, original, suppressed)
        if not target or target[0] != sid:
            continue
        if not all(contact.eligible_owner_statement(s, row, suppressed, allow_todo=True) for row, _ in original):
            continue
        refs = target[1]
        if any(contact._private(json.loads(s.get(Record, key).payload)) for key in refs):
            continue
        if due <= current and data.get("reminded_at"):
            delivery = _delivery(s, data, card, sid, suppressed)
            if delivery:
                waiting.append(_Task(due, card, [*refs, delivery], bool(_IMPORTANT.search(data["title"]))))
        elif plan and due > current:
            upcoming.append(_Task(due, card, refs))

    if len(waiting) >= 2 or (waiting and waiting[0].important):
        waiting.sort(key=lambda task: not task.important)  # Explicit priority, then chronological order.
        selected = waiting[:LIMIT]
        count = len(selected)
        reply = ("这件要紧的事处理好了吗？做完了就勾一下，想晚点再做也可以。"
                 if count == 1 else f"我把还没勾选的 {count} 项待办放在一起了。做完的可以勾选，剩下的可以改时间。")
        item = dict(trigger="todo_followup", key=check_key, reason="已提醒的待办还没勾选。",
                    reply=reply, reminder=receipt([task.card for task in selected], "list"))
    elif plan and len(upcoming) >= 2:
        selected = upcoming[:LIMIT]
        first = selected[0].due.astimezone(contact.ZONE).replace(second=0, microsecond=0)
        same_time = sum(task.due.replace(second=0, microsecond=0) == first for task in selected)
        tip = (f"有 {same_time} 项都排在北京时间 {first:%H:%M}，可以先挑最要紧的一项。"
               if same_time > 1 else f"最早一项在北京时间 {first:%H:%M}，可以先给它留一段时间。")
        count = "至少" if len(upcoming) > LIMIT else ""
        item = dict(trigger="todo_plan", key=plan_key, reason="今天有多项待办，可以提前理顺时间。",
                    reply=f"今天接下来还有{count} {len(selected)} 项待办，{tip}原来的提醒时间都保留着。")
    else:
        return None
    item.update(source_id=selected[0].card.id, refs=[ref for task in selected for ref in task.refs],
                todo_revisions={task.card.id: task.card.revision for task in selected})
    return owner, item
