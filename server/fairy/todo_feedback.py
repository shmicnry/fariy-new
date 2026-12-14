"""Resolve explicit positions against one unmodified, visible checklist."""
import json
import re
from datetime import timedelta, timezone

from .card_schedule import aware_time
from .chat_reminders import NUM, local_zone, number, resolve_time
from .store import Record
from .todo_groups import receipt

_SELECTOR = re.compile(rf"(?:(?P<mode>第|前|最后)(?P<n>{NUM})[件项个条]|(?P<all>全部|所有)(?:待办)?)(?P<verb>.+)")
_DONE = re.compile(r"我?也?(?:已经?|都|刚刚)?(?:做完|完成|办完|搞定)(?:了|啦)?")
_DELAY = re.compile(rf"(推迟|延后|延期|稍后)?(?:再过|过)?({NUM})分钟(?:以后|后)?(?:再)?(提醒我(?:一下)?)?")
_TOMORROW = re.compile(r"(?:推迟到|改到|延到)明天|明天(?:再说|再提醒我|再做)")
_CHANGED = "这张清单已有变化，我没有改动。请再问我「有哪些待办」核对最新状态。"
_CLARIFY = "我没能确定要改哪几项，这次没有改动。可以点对应卡片，或查看清单后说「第二项完成了」。"


def group_request(words):
    return bool(_SELECTOR.match(words) and re.search(r"完成|做完|办完|搞定|分钟|明天|延期|推迟|延后", words))


def _indices(match, size):
    if match["all"]:
        return range(size)
    count = number(match["n"])
    if not 1 <= count <= size:
        return ()
    if match["mode"] == "第":
        return (count - 1,)
    return range(count) if match["mode"] == "前" else range(size - count, size)


def _permission(source):
    route = source.get("model_route") or {}
    state = source["reminder"]["state"]
    if state == "due":
        return route.get("provider") == "reminder_due" and source.get("hidden_roles") == ["user"]
    if state == "list" and route.get("provider") == "initiative":
        return route.get("trigger") == "todo_followup" and source.get("hidden_roles") == ["user"]
    return (state in ("created", "list") and source.get("owner_chat") is True
            and not source.get("call_only") and not source.get("hidden_roles"))


def respond_group(service, session, turn, data, latest, source, intent):
    if source["reminder"]["state"] == "updated":
        # Consecutive numbered replies retain the original positions and expiry.
        # A prior edit is never itself a new list, even if it affected one row.
        if (intent[0] != "selection" or latest.status != "completed" or source.get("hidden_roles")
                or not source.get("owner_chat") or not source["reminder"].get("list_turn_id")):
            return None
        latest = session.get(Record, source["reminder"]["list_turn_id"])
        if not latest or latest.scope != "owner" or latest.kind != "turn":
            return _CHANGED
        source = json.loads(latest.payload)
        if (not (source.get("reminder") or {}).get("items")
                or (source.get("session_id") or "legacy") != (data.get("session_id") or "legacy")):
            return _CHANGED
    group = source["reminder"]
    now, sent = aware_time(turn.created_at), aware_time(latest.created_at)
    if (latest.status != "completed" or not _permission(source) or group.get("subtype") != "todo"
            or not sent or not now or not timedelta() <= now - sent <= timedelta(hours=12)
            or data.get("hidden_roles")):
        return _CHANGED if intent[0] == "selection" else None
    single = len(group["items"]) == 1
    if intent[0] == "selection":
        words, zone_name = intent[1]
    elif single and intent[0] in ("snooze", "done"):
        words = "第一项" + (f"{intent[1]}分钟后提醒我" if intent[0] == "snooze" else "完成")
        zone_name = None
    else:
        return _CLARIFY
    zone = local_zone(zone_name)
    if zone is None:
        return "没能确认设备时区，待办没有改动。"
    changes = {}
    replies = []
    for chunk in re.split(r"[,;。]", words):
        match = _SELECTOR.fullmatch(chunk.strip())
        if not match:
            return _CLARIFY
        if group.get("truncated") and (match["all"] or match["mode"] == "最后"):
            return "这张清单只显示前十项，我没有改动。请按编号指定要处理的事项。"
        indices = _indices(match, len(group["items"]))
        if not indices:
            return _CLARIFY
        verb = match["verb"].strip()
        delay = _DELAY.fullmatch(verb)
        tomorrow = _TOMORROW.fullmatch(verb)
        if not (_DONE.fullmatch(verb) or tomorrow or delay):
            return _CLARIFY
        for index in indices:
            ref = group["items"][index]
            row = session.get(Record, ref["card_id"])
            if (not row or row.kind != "card" or row.scope != "owner" or row.status != "active"
                    or row.revision != ref["card_revision"]):
                return _CHANGED
            payload = json.loads(row.payload)
            if (payload.get("subtype") != "todo" or payload.get("title") != ref["title"]
                    or (group["state"] == "due" and payload.get("due_turn_id") != latest.id)):
                return _CHANGED
            if row.id in changes:
                return _CLARIFY
            title = f"「{payload['title']}」"
            when = None
            if tomorrow:
                original = aware_time(payload.get("remind_at"))
                if not original:
                    return f"{title}还没定时间，明天几点提醒你？这次还没改动。"
                when, error = resolve_time(f"明天 {original.astimezone(zone):%H:%M}", now.astimezone(zone))
                if error:
                    return f"{error} 这次没有改动。"
                replies.append(f"{title}明天 {when:%H:%M} 再提醒你")
            elif delay:
                if not delay[1] and not delay[3]:
                    return _CLARIFY
                minutes = number(delay[2])
                if not 1 <= minutes <= 1440:
                    return _CLARIFY
                when = now.astimezone(timezone.utc) + timedelta(minutes=minutes)
                replies.append(f"{title}{minutes} 分钟后再提醒你")
            else:
                replies.append(f"{title}已完成")
            changes[row.id] = (row, when)

    # No writes until every selection, deadline and revision has been validated.
    updated = []
    for row, when in changes.values():
        updated.append(service._apply_response(session, row.id, row.revision,
                                               "snooze" if when else "complete", scheduled_at=when))
    data["reminder"] = {**receipt(updated, "updated"), "list_turn_id": latest.id}
    return "，".join(replies) + "。"
