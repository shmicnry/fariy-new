"""Resume the original goal, never an old grant. All writes use the owner lock."""
from datetime import datetime, timedelta, UTC
import json
import re

from sqlalchemy import select, text as sql, tuple_

from . import briefings, capability_center, initiative, v18_brief
from .service import fail
from .store import Record, view

_RESUME = re.compile(r"(?:请|帮我)?(?:接着|继续)(?:处理|办理|办|完成|设置)?(?:昨天|上次|之前|刚才)?(?:的)?(?:事情|事|任务|(?i:mac)任务|桌面任务|提醒|简报|新闻简报|气温简报|第[一二三四五12345]项)(?:吧|做)?")
_TITLE = "每日新闻与气温简报"


def track(db, s, row, data):
    if data.get("call_only") or not data.get("owner_chat") or initiative._private(data):
        return
    route = data.get("model_route") or {}
    draft = route.get("weather_draft")
    if not route.get("brief_request"):
        return
    subscription_changed = route.get("daily_brief") or route.get("brief_cancelled")
    cancelled = (route.get("v18_task") or {}).get("state") == "cancelled"
    sid = data.get("session_id") or "legacy"
    if draft or cancelled or subscription_changed:
        for old in s.scalars(_rows(sid)):
            if subscription_changed or view(old)["turn_id"] in data["source_ids"]:
                old.status = "superseded"
                old.revision += 1
    if draft:
        # No city, original words, location grant, model answer, or picture in this record.
        db.add(s, "owner", "continuity_goal", dict(topic=sid, turn_id=row.id, source_ids=[row.id],
                                                   receipt=route["draft_receipt"]), "paused")


def _rows(sid=None):
    stmt = select(Record).filter_by(scope="owner",kind="continuity_goal",status="paused")
    if sid:
        stmt = stmt.where(initiative.DATA["topic"].astext == sid)
    return stmt.order_by(Record.created_at.desc(), Record.id.desc())


def _valid(s, row, suppressed):
    entry = view(row)
    prior = s.get(Record, entry["turn_id"])
    source = initiative.eligible_owner_statement(s, prior, suppressed, allow_brief=True)
    if not source or not briefings._visible(s, source["source_ids"], suppressed):
        return
    route = source.get("model_route") or {}
    draft = route.get("weather_draft")
    age = datetime.now(UTC) - datetime.fromisoformat(prior.created_at)
    if (draft and not route.get("draft_cancelled") and timedelta() <= age < timedelta(days=7)
            and (source.get("session_id") or "legacy") == entry["topic"]
            and entry["receipt"] == route.get("draft_receipt") == briefings._receipt(
                prior.id, source, source["source_ids"], [draft, source["reply"]])):
        return prior, source, draft


def _clock(draft):
    t = draft["minute"]
    return f"北京时间 {t // 60:02}:{t % 60:02}" if t is not None else "发送时间待确认"


def pending(s, sid=None):
    suppressed = initiative._suppressed(s)
    for row in s.scalars(_rows(sid).limit(50)):
        if checked := _valid(s, row, suppressed):
            yield row, checked


def project(s):
    result = []
    for row, (_, source, draft) in pending(s):
        step = source["model_route"]["v18_task"]["next_step"]
        result.append(dict(id=row.id, revision=row.revision, title=_TITLE, state="待继续",
                           detail=_clock(draft) + " · " + step + "。回原话题说「继续上次的简报」"))
    return result


def cancel(service, s, id, revision):
    row = service.get(s, id, "continuity_goal")
    if row.revision != revision or row.status != "paused":
        fail(409, "goal_changed")
    row.status, row.revision = "cancelled", row.revision + 1
    prior = service.get(s, view(row)["turn_id"], "turn")
    if prior.status == "completed":
        data = json.loads(prior.payload)
        route = data["model_route"]
        route["draft_cancelled"] = True
        v18_brief.task(route, "cancelled", "已取消草稿，原订阅不变")
        prior.payload = json.dumps(data, ensure_ascii=False)
        prior.revision += 1
    service.db.emit(s, "owner", "continuity.cancelled", {"id":id})


def location_next(s, turn, refs):
    rows = list(pending(s, turn.get("session_id") or "legacy"))
    if len(rows) != 1:
        return ""
    prior, source, draft = rows[0][1]
    if (datetime.fromisoformat(turn["created_at"]) - datetime.fromisoformat(prior.created_at)
            > timedelta(minutes=15)):
        return ""
    refs[prior.id] = prior.revision
    schedule = "计划在" + _clock(draft) + " 发送的" if draft["minute"] is not None else ""
    return schedule + _TITLE + "仍待确认。" + source["model_route"]["v18_task"]["next_step"] + "。"


def handle(service, turn, text):
    words = re.sub(r"[\s。！？?!，,]", "", text)
    if words == "继续设置简报" or not _RESUME.fullmatch(words):
        return
    return service.finish_turn(turn["id"], check_goals=True)


def resume(s, turn, source, route, refs, data):
    sid = source.get("session_id") or "legacy"
    choice = next((checked for _, checked in pending(s, sid)
                   if checked[0].id == route["resume_checkpoint"]), None)
    if not choice or initiative._private(source):
        return "这个话题没有可安全续办的简报草稿。可以先查看每日简报或重新提出安排。"
    old, prior, draft = choice
    if draft["replacing"] != data.get("brief_turn"):
        return "原订阅已经变化，不能直接沿用草稿。请先查看每日简报。"
    refs.extend([old.id, *prior["source_ids"]])
    route["review_level"] = "plan"
    route["resumed_from"] = old.id
    block = capability_center.news_block(s, data)
    return v18_brief._draft(turn, source, refs, route, data, draft["minute"], draft["period"], draft["start"], None,
                            "我已重新核对订阅和权限。没有沿用上次的定位或保存许可。", block)


_DESKTOP = {"queued": "排队中", "awaiting_approval": "待确认", "running": "进行中",
            "paused": "已暂停", "failed": "失败", "unknown": "待核实", "blocked": "受阻"}
_DELIVERY = {"scheduled": "已安排", "pending": "待发送", "blocked": "受阻",
             "missed": "已错过", "posted": "已发到聊天"}


def current(s, service, turn=None):
    """Read original receipts, not an independently writable task list."""
    from . import awareness, home_continuity

    sid = (turn.get("session_id") or "legacy") if turn else None
    now = datetime.now(UTC)
    for _, (origin, data, draft) in pending(s, sid):
        yield "brief", origin, dict(kind="goal", title=_TITLE, state="待确认", detail=_clock(draft),
                                    next_step=data["model_route"]["v18_task"]["next_step"])
    seen = set()
    for origin, data, route in awareness._events(s, service, turn=turn, work_only=True):
        if initiative._private(data):
            continue
        topic = data.get("session_id") or "legacy"
        reminder = data.get("reminder")
        if reminder and topic not in seen:
            seen.add(topic)
            if (reminder["state"] in ("pending", "proposed") and 0 <= awareness._age(origin, now) <= 900
                    and not route.get("brief_request")):
                task = awareness.task_summary(route, reminder)
                yield reminder.get("subtype", "reminder"), origin, dict(kind="goal", title=task["goal"], state="待确认",
                    detail="尚未确认，未执行新操作", next_step=task["next_step"])
        if route.get("provider") != "home" or not route.get("desktop_task"):
            continue
        row = s.get(Record, route["desktop_task"])
        if not row or row.kind != "home_task" or row.scope != "owner" or row.status not in _DESKTOP:
            continue
        task = view(row)
        if not task.get("desktop") or task.get("desktop_topic") != topic:
            continue
        item = home_continuity._item(task, now, (), (), s)
        state = "待核实" if item["expired"] else _DESKTOP[row.status]
        yield "mac", origin, dict(kind="goal", title="Mac 桌面任务", state=state,
                                  detail=f"北京时间 {datetime.fromisoformat(origin.created_at).astimezone(initiative.ZONE):%m月%d日 %H:%M} 提交",
                                  next_step=item["next_step"])


def overview(s, service, review):
    items = []
    if review:
        items.append(review)
    if delivery := briefings.fulfillment(s):
        items.append(dict(delivery, kind="delivery", state=_DELIVERY[delivery["state"]]))
    for _, _, item in current(s, service):
        items.append(item)
        if len(items) >= 8:
            break
    return items


def _typed(data):
    return data.get("media_type", "text") == "text" and not data.get("call_only")


def _simple_draft(origin):
    data = view(origin)
    draft = data.get("reminder") or {}
    return (_typed(data) and draft.get("state") == "pending" and draft.get("subtype") == "reminder"
            and draft.get("title") and not any(draft.get(k) for k in
                ("awaiting_title", "edit", "edit_target", "suggested_source", "fixed_time")))


def reminder_source(s, service, turn, previous):
    """Follow a checked reference only while it is still the current draft in this topic."""
    route = previous.get("model_route") or {}
    key = route.get("resume_reminder")
    if (not key or key not in previous.get("source_ids", ()) or route.get("provider") != "home"
            or not _typed(turn) or not _typed(previous) or initiative._private(previous)):
        return
    for kind, origin, _ in current(s, service, turn):
        if (kind == "reminder" and origin.id == key and origin.revision == route.get("resume_revision")
                and _simple_draft(origin)):
            return view(origin)


def check(service, s, row, source):
    """A generic 'continue' is never an approval. Only text can reopen a draft."""
    words = source["text"]
    route = dict(provider="home", cloud_used=False, review_level="recheck")
    target = ("brief" if "简报" in words else "mac" if re.search("mac|桌面", words, re.I)
              else "reminder" if "提醒" in words else None)
    turn = view(row)
    items = [] if initiative._private(source) else [
        obj for obj in current(s, service, turn) if not target or obj[0] == target]
    if not items:
        return "这个话题里没有可核实的待续任务。你想继续哪件事？", route
    if which := re.search(r"第([一二三四五12345])项", re.sub(r"[\s。！？?!，,]", "", words)):
        from .awareness import _events

        previous = next(_events(s, service, turn=turn, limit=1), None)
        choices = previous[2].get("goal_choices", []) if previous else []
        index = "一二三四五12345".index(which[1]) % 5
        items = [(kind, origin, item) for kind, origin, item in items
                 if index < len(choices) and [origin.id, origin.revision] == choices[index]]
        if not items:
            return "编号已失效，请重新查看待续任务。", route
    if len(items) > 1:
        lines = ["有多项任务，请说「继续第几项」。"]
        route["goal_choices"] = []
        for i, (_, origin, item) in enumerate(items[:5], 1):
            route["goal_choices"].append([origin.id, origin.revision])
            source["source_ids"].append(origin.id)
            lines.append(f"第{i}项 · {item['title']}（{item['state']}）{item['detail']}")
        return "\n".join(lines), route
    kind, origin, item = items[0]
    if kind == "brief" and _typed(source):
        route.update(briefings._ROUTE, resume_checkpoint=origin.id)
        return briefings.handle(service.db, s, row, words, route, references=source["source_ids"]), route
    source["source_ids"].append(origin.id)
    if kind == "reminder" and _typed(source) and _simple_draft(origin):
        from .chat_reminders import time_gap

        route.update(resume_reminder=origin.id, resume_revision=origin.revision)
        from .expression import Gap

        prior = view(origin)
        saved = (prior.get("model_route") or {}).get("gap")
        gap = Gap(**saved) if saved else time_gap(prior["reminder"]["expression"])
        route["gap"] = gap.record()
        return gap.say(), route
    return f"{item['title']}（{item['state']}）{item['next_step'].rstrip('。')}。", route


def referent(service, turn, *, max_seconds=600):
    """A display-only change can carry its verified source, never its authority."""
    child = None
    for data, refs in adjacent(service, turn, 4, max_seconds=max_seconds):
        if child and (child["reply"] != data["reply"] or data["_turn_id"] not in child.get("source_ids", [])):
            return
        if not (data.get("model_route") or {}).get("reformatted"):
            return data, refs
        child = data


def adjacent(service, turn, depth=1, *, after_card_request=False, max_seconds=600):
    """Return newest first, with revision fences. Never jump over a hidden or failed turn."""
    with service.db.sessions() as s:
        rows = s.scalars(select(Record).filter_by(kind="turn", scope="owner").where(
            tuple_(Record.created_at, Record.id) < (turn["created_at"], turn["id"]),
            sql("coalesce(payload::jsonb->>'session_id','legacy')=:topic")
            .bindparams(topic=turn.get("session_id") or "legacy"),
        ).order_by(Record.created_at.desc(), Record.id.desc()).limit(depth)).all()
        if not rows or (after_card_request and "卡片" not in json.loads(rows[0].payload).get("text", "")):
            return []
        policy = service.policy(s)
        suppressed = set(json.loads(policy.payload).get("suppressed_source_ids", []))
        refs = {policy.id: policy.revision}
        result = []
        for row in rows:
            data = json.loads(row.payload)
            data["_turn_id"] = row.id
            route = data.get("model_route") or {}
            if "decision_epoch" in route:
                from . import embodiment
                host = embodiment.authority(s)
                if not embodiment.matches(host) or route["decision_epoch"] != view(host)["epoch"]:
                    break
            if (row.status != "completed" or not data.get("owner_chat") or not data.get("reply")
                    or not timedelta() <= datetime.fromisoformat(turn["created_at"]) - datetime.fromisoformat(row.created_at)
                    <= timedelta(seconds=max_seconds) or data.get("call_only") or data.get("media_type", "text") != "text"
                    or initiative._private(data) or data.get("media_ref") or data.get("memory_proposal_ids")
                    or data.get("reminder") or data.get("practice") or data.get("card_response")
                    or any(route.get(k) for k in ("language_hint", "action_check", "contact_status",
                        "attachment_source_turn_id", "location_result", "answer_basis", "v18_task"))):
                break
            for key in [row.id, *data.get("source_ids", [])]:
                rec = s.get(Record, key)
                if (not rec or key in suppressed or rec.scope != "owner" or rec.kind == "world_claim"
                        or not service.snapshot_source_valid(rec, rec.revision, s)
                        or (rec.kind == "turn" and json.loads(rec.payload).get("call_only"))):
                    return result
                refs[key] = rec.revision
            result.append((data, dict(refs)))
        return result
