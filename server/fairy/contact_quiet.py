"""Transient availability for quiet hours. No sleep log or profile is written."""

import json
import re
from datetime import UTC, timedelta

from . import initiative
from .contact_availability import ordinary_text
from .store import Record


# Longer than the 10-minute conversation guard and 30-minute sharing delay.
_RECENT = timedelta(minutes=45)
_GAP = timedelta(minutes=20)
_REST = timedelta(hours=8)
_SLEEP = (r"(?:晚安(?:啦|了|呀|哦)?|我?(?:现在|这就)?先?(?:要|准备)?去?睡(?:觉)?了[啊呀哈啦]?)"
          r"(?:[，,。] *(?:明天见|明天聊|晚安|我先睡了|我去睡了))?")
_AWAKE = (r"我(?:现在|这会儿|今晚|今天)?(?:还(?:没(?:有)?睡(?:觉|着)?|醒着)|"
          r"(?:还)?(?:正在|在|要)?熬夜|(?:刚刚?|已经|又)?(?:醒了|起床了|睡醒了))"
          r"(?:呢|啊|呀|哦|啦)?(?:[，,] *可以来?找我(?:聊天)?了?)?")
_SIGNAL = re.compile(rf"^ *(?:Fairy[，,] *)?(?:({_SLEEP})|{_AWAKE})[。！! ]*$", re.I)


def _statements(s, query):
    suppressed = None
    for row in s.scalars(query.limit(32)):
        data = json.loads(row.payload)
        stamp = initiative._instant(row.created_at)
        if not stamp or data.get("retry_of") or not ordinary_text(row, data):
            continue
        if suppressed is None:
            suppressed = initiative._suppressed(s)
        if initiative.eligible_owner_statement(s, row, suppressed):
            yield stamp.astimezone(UTC), data["text"].strip()


def _conversation(s, query, since):
    # Two distinct, nearby statements. A double submit or a lone task is not evidence.
    first = None
    for stamp, text in _statements(s, query.where(Record.created_at > since.isoformat())):
        if first is None or first[0] - stamp > _GAP:
            first = stamp, text
        elif text != first[1] and stamp != first[0]:
            return first[0]
    return None


def pause(s, current, in_window):
    """Explicit rest supersedes earlier activity, even across the morning boundary."""
    current = current.astimezone(UTC)
    recent = current - _RECENT
    query = initiative._chat_turns().where(Record.created_at <= current.isoformat())
    # Search for the last explicit signal separately so a long conversation
    # cannot consume the limited scan before a bedtime statement is checked.
    signals = query.where(Record.created_at > (current - _REST).isoformat(),
                          initiative.DATA["text"].astext.op("~*")(_SIGNAL.pattern))
    for stamp, words in _statements(s, signals):
        match = _SIGNAL.fullmatch(words)
        if not match:
            continue
        if match[1]:
            resumed = _conversation(s, query, stamp)
            if not resumed:
                return "resting"
            return "quiet" if in_window and resumed <= recent else None
        if stamp > recent:
            return None
        break
    if in_window:
        resumed = _conversation(s, query, recent - _GAP)
        if not resumed or resumed <= recent:
            return "quiet"
    return None
