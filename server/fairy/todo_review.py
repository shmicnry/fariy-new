"""Explicit local review of visible chat tasks for the device's current day."""

import json
import re
import unicodedata
from datetime import datetime, timedelta

from sqlalchemy import case, func

from . import expression as feedback_text
from .card_schedule import aware_time
from .chat_reminders import local_zone
from .initiative import DATA, _records, _suppressed
from .reminder_delivery import _chat_origins, _destination
from .store import Record


_SCOPE = r"(?:(?:所有|全部)话题的?)?"
_DAY = rf"{_SCOPE}我?今天我?的?{_SCOPE}"
_TASKS = r"待办(?:事项)?"
_RECAP = r"(?:复盘|总结)(?:一下)?"
_REVIEW = re.compile(
    rf"(?:请|请帮我|帮我)?(?:看看|查一下|列出)?(?:"
    rf"{_RECAP}{_DAY}{_TASKS}|{_DAY}{_RECAP}{_TASKS}|{_DAY}{_TASKS}的?(?:复盘|总结)|"
    rf"(?P<done>{_DAY}(?:已经|已)?(?:完成|做完|办完)了?哪些{_TASKS}))"
)
_LIMIT = 10


def answer_if_requested(service, question, timezone_name, session_id=None):
    words = unicodedata.normalize("NFKC", question).strip().rstrip("。?! ").strip()
    match = _REVIEW.fullmatch(words)
    if not match:
        return None
    zone = local_zone(timezone_name)
    if not zone:
        return feedback_text.ZONE.say(), {}
    today = datetime.now(zone).date()
    all_topics = "话题" in words
    sections = {"completed": []}
    if not match["done"]:
        sections["active"] = []
    # A completed card no longer has remind_at. An undated card only belongs
    # to the day it was created, never every subsequent day's review.
    stamp = case((Record.status == "completed", DATA["completed_at"].astext),
                 else_=func.coalesce(DATA["remind_at"].astext, Record.created_at))
    query = _records("card", Record.status.in_(list(sections)), DATA["subtype"].astext == "todo",
                     stamp >= (today - timedelta(days=2)).isoformat(),
                     stamp < (today + timedelta(days=3)).isoformat())
    snapshots = {}
    with service.db.sessions() as s:
        rows = []
        for card, raw in s.execute(query.add_columns(stamp).order_by(Record.created_at, Record.id)):
            when = aware_time(raw)
            if when and when.astimezone(zone).date() == today:
                rows.append((when.astimezone(zone), card))
        origins = _chat_origins(s, [card.id for _, card in rows]) if rows else {}
        suppressed = _suppressed(s)
        for when, card in sorted(rows, key=lambda pair: pair[0]):
            payload = json.loads(card.payload)
            target = _destination(service, s, card, payload, origins[card.id], suppressed)
            if not target or (not all_topics and target[0] != (session_id or "legacy")):
                continue
            label = (when.strftime("%H:%M") if card.status == "completed" or payload.get("remind_at")
                     else "未定时间")
            sections[card.status].append(f"{label}　{payload['title']}")
            for key in target[1]:
                snapshots[key] = s.get(Record, key).revision
    where = "所有话题" if all_topics else "这段聊天"
    lines = [f"今日待办复盘 · {where}"]
    for status, entries in sections.items():
        label = "今天已完成" if status == "completed" else "今天到期或新记下、还没勾选的待办"
        suffix = "（仅列前十项）" if len(entries) > _LIMIT else ""
        lines.append(f"{label} {len(entries)} 项{suffix}")
        lines.extend(entries[:_LIMIT])
    return "\n".join(lines), snapshots
