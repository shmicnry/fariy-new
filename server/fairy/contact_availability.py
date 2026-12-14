"""Temporary owner availability, derived on demand without retaining another transcript."""

import json
import re
from datetime import UTC, datetime, timedelta

from . import initiative
from .service import Service
from .store import Record


_DAY = timedelta(days=1)
_SHORT = timedelta(hours=2)
_BUSY = r"我(?:现在|这会儿|目前)?(?:(?:很|有点|比较|正在|在|正)?忙(?:着呢)?|(?:要|正在|在|正|要去)开会了?)"
_RECENT = r"我(?:最近|这几天|这段时间)(?:很|有点|比较|特别|挺)?忙"
_PAUSE = r"(?:请?先?(?:别|不要)打扰我了?|等我忙完了?再来?(?:找我|联系我|聊))"
_LONG = rf"(?:{_RECENT}|(?:(?:{_BUSY}|{_RECENT})[，,。] *)?{_PAUSE})"
_FREE = r"我(?:已经|现在|刚刚|这会儿)?(?:忙完|有空|开完会)了(?:[，,] *可以来?找我了)?"
# Share the exact full-sentence filter with PostgreSQL. Keep questions and quotes out.
_SIGNAL = re.compile(rf"^ *(?:Fairy[，,] *)?(?:({_FREE})|({_LONG})|{_BUSY})[。！! ]*$", re.I)


def ordinary_text(row, data):
    """Do not take commands, replay, attachments or speech recognition as a change of availability."""
    route = data.get("model_route") or {}
    perception = (data.get("cognition") or {}).get("perception") or {}
    return not (
        data.get("call_only") or data.get("media_ref") or data.get("asr_text") is not None
        or perception.get("channel", "text") != "text" or data.get("retried_by")
        or ("evidence_id" in perception and perception["evidence_id"] != data.get("evidence_id"))
        or route.get("provider") not in (None, "ollama", "cloud")
        or route.get("attachment_source_turn_id") or not Service(None).source_eligible(row)
    )


def busy_until(s, current: datetime) -> datetime | None:
    """Return the UTC end of the longest live pause since the last explicit recovery."""
    current = current.astimezone(UTC)
    # Filter before LIMIT so ordinary conversation cannot displace a recent request.
    candidates = initiative._owner_turns().where(
        Record.created_at > (current - _DAY).isoformat(),
        Record.created_at <= current.isoformat(),
        initiative.DATA["call_only"].astext.is_distinct_from("true"),
        initiative.DATA["text"].astext.op("~*")(_SIGNAL.pattern),
    ).limit(32)
    end = None
    suppressed = None
    for row in s.scalars(candidates):
        data = json.loads(row.payload)
        if not ordinary_text(row, data):
            continue
        signal = _SIGNAL.fullmatch(data["text"])
        stamp = initiative._instant(row.created_at)
        if not signal or not stamp:
            continue
        if suppressed is None:
            suppressed = initiative._suppressed(s)
        if not initiative.eligible_owner_statement(s, row, suppressed):
            continue
        recovery, long_pause = signal.groups()
        if recovery:
            break
        until = stamp.astimezone(UTC) + (_DAY if long_pause else _SHORT)
        if until > current and (not end or until > end):
            end = until
        if long_pause:
            break  # Earlier statements cannot outlast this full-day pause.
    return end
