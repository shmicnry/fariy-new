"""Conservative reply handling for the just-delivered card in this chat."""

import json
import re
import unicodedata
from datetime import timedelta

from sqlalchemy import select, text, tuple_

from .card_schedule import aware_time
from .chat_reminders import NUM, number
from .store import Record


_DELAY = re.compile(rf"(?:再过|过)?({NUM})分钟(?:以后|后)(?:再)?提醒我(?:一下)?")
_DONE = re.compile(r"(?:这件事|这个待办|这条待办)?我?(?:已经|刚刚|刚)?(?:做完|完成|办完|搞定)(?:了|啦)?")
_AWAKE = re.compile(r"我(?:已经|刚刚|刚)?(?:起床|起|醒)(?:了|啦)")
_SEEN = re.compile(r"(?:我)?(?:知道|收到|看见)(?:了|啦)")


def feedback(text, timezone_name=None):
    if len(text) > 200:
        return None
    words = unicodedata.normalize("NFKC", text).strip().rstrip("。!").strip()
    from .todo_feedback import group_request

    if group_request(words):
        return "selection", (words, timezone_name)
    if match := _DELAY.fullmatch(words):
        minutes = number(match[1])
        if 1 <= minutes <= 1440:
            return "snooze", minutes
    for pattern, intent in ((_DONE, "done"), (_AWAKE, "awake"), (_SEEN, "seen")):
        if pattern.fullmatch(words):
            return intent, None
    return None


def respond(service, session, turn, data, intent):
    """Read and act under one writer lock. No target means normal conversation."""
    if (not data.get("owner_chat") or data.get("call_only") or data.get("hidden_roles")
            or data.get("media_type", "text") not in ("text", "audio")):
        return None
    topic = data.get("session_id") or "legacy"
    previous = session.scalars(select(Record).where(
        Record.scope == "owner", Record.kind == "turn",
        tuple_(Record.created_at, Record.id) < (turn.created_at, turn.id),
        text("coalesce(payload::jsonb->>'session_id','legacy') = :topic").bindparams(topic=topic),
    ).order_by(Record.created_at.desc(), Record.id.desc()).limit(2)).all()
    if not previous:
        return None
    latest = previous[0]
    source = json.loads(latest.payload)
    if (source.get("reminder") or {}).get("items"):
        from .todo_feedback import respond_group

        return respond_group(service, session, turn, data, latest, source, intent)
    if intent[0] == "selection":
        return None
    if (latest.status != "completed" or source.get("hidden_roles") != ["user"]
            or (source.get("model_route") or {}).get("provider") != "reminder_due"
            or aware_time(turn.created_at) - aware_time(latest.created_at) > timedelta(hours=12)):
        return None
    if len(previous) > 1 and (json.loads(previous[1].payload).get("model_route") or {}).get("provider") == "reminder_due":
        return "刚才有多张卡片到点了，请在对应的卡片上操作，我还没有改动。"
    receipt = source.get("reminder") or {}
    row = session.get(Record, receipt.get("card_id")) if receipt.get("card_id") else None
    if (not row or row.scope != "owner" or row.kind != "card" or row.status != "active"
            or receipt.get("card_revision") != row.revision):
        return "这张卡片的状态已变化，我没有重复处理。"
    card = json.loads(row.payload)
    if card.get("due_turn_id") != latest.id or not card.get("reminded_at"):
        return "这次提醒已变化，请查看最新卡片。"
    kind = card.get("subtype")
    purpose, minutes = intent
    action = "complete"
    if purpose == "snooze" and kind in ("todo", "reminder"):
        action = "snooze"
        reply = f"好，{minutes} 分钟后再提醒你。"
    elif purpose == "seen" and kind == "anniversary":
        action = "acknowledge"
        reply = "好，这次纪念日提醒已确认。" + ("下次仍会按计划提醒你。" if card.get("repeat_yearly") else "")
    elif purpose == "awake" and kind == "reminder" and card.get("wake_up"):
        reply = "早呀，这次叫醒就到这里。"
    elif purpose == "done" and kind == "todo":
        reply = "好，这项待办已标记为完成。"
    elif purpose in ("done", "seen") and kind == "reminder" and not card.get("wake_up"):
        reply = "收到，这次提醒已完成。"
    else:
        return "好，待办还留着，做完后告诉我就行。" if kind == "todo" and purpose == "seen" else None
    service._apply_response(session, row.id, row.revision, action, minutes)
    result = {"snooze": "rescheduled", "complete": "completed", "acknowledge": "acknowledged"}[action]
    data["card_response"] = {
        "card_id": row.id, "card_revision": row.revision, "subtype": kind,
        "action": action, "execution": f"{kind}_{result}", "due_turn_id": latest.id,
    }
    return reply
