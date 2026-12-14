"""Calendar handling shared by manual cards and the dispatch worker."""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def aware_time(value):
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is not None:
            stamp.astimezone(timezone.utc)  # Reject dates that overflow when normalized.
            return stamp
    except (ValueError, TypeError, OverflowError):
        pass
    return None


def next_yearly(stamp, zone_name, now):
    """Preserve local date and wall time. Skip missing leap dates, never drift after DST."""
    try:
        zone = ZoneInfo(zone_name)
        anchor = stamp.astimezone(zone)
        start = max(anchor.year + 1, now.astimezone(zone).year)
        for year in range(start, min(start + 9, 10000)):
            try:
                local = anchor.replace(year=year, fold=0)
            except ValueError:
                continue  # February 29 in a non-leap year.
            # For a missing spring-forward time use the later wall time on that date.
            actual = local.astimezone(timezone.utc).astimezone(zone)
            if actual.astimezone(timezone.utc) > now:
                return actual.isoformat()
    except (ValueError, TypeError, OverflowError, ZoneInfoNotFoundError):
        pass
    return None


def prepare_delivery(card, data, current):
    """Advance an unacknowledged yearly card just once, under the worker's writer lock."""
    annual = data.get("subtype") == "anniversary" and data.get("repeat_yearly") is True
    rollover = bool(data.get("reminded_at"))
    if rollover and not annual:
        return False
    due = aware_time(data.get("next_remind_at" if rollover else "remind_at"))
    if not due or due > current:
        return False
    if annual:
        anchor = aware_time(data.get("annual_anchor")) or due
        following = next_yearly(anchor, data.get("timezone"), current)
        if not following:
            return False
        if rollover:
            data.setdefault("chat_revision", card.revision)
            card.revision += 1  # An old tap must never acknowledge a different year.
            data["remind_at"] = data["next_remind_at"]
            data.pop("due_turn_id", None)
        data["next_remind_at"] = following
        data.pop("acknowledged_turn_id", None)
        data.pop("acknowledged_at", None)
    data.pop("snoozed_turn_id", None)
    data["reminded_at"] = current.isoformat()
    return True
