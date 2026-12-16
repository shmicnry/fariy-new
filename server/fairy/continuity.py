"""Resume the original goal, never an old grant. All writes use the owner lock."""
from datetime import datetime, timedelta, UTC
import json
import re

from sqlalchemy import select

from . import briefings, capability_center, initiative, outlook, v18_brief
from .service import fail
from .store import Record, view

_RESUME = re.compile(r"(?:请|帮我)?(?:接着|继续)(?:处理|办理|办|完成|设置)?(?:昨天|上次|之前|刚才)?(?:的)?(?:事情|事|任务|简报|新闻简报|气温简报|第[一二三四五12345]项)(?:吧|做)?")
_TITLE = "每日新闻与气温简报"


def track(db, s, row, data):
    if data.get("call_only") or not data.get("owner_chat") or initiative._private(data):
        return
    route = data.get("model_route") or {}
    draft = route.get("weather_draft")
    if not route.get("brief_request"):
        return
    finished = route.get("daily_brief") or (route.get("v18_task") or {}).get("state") == "cancelled"
    sid = data.get("session_id") or "legacy"
    if draft or finished or data.get("reply") == "已取消每日简报。":
        for old in s.scalars(_rows(sid)):
            if (not draft or view(old)["turn_id"] in data["source_ids"]):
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
    return service.finish_turn(turn["id"], briefing=True,
                               metadata=dict(briefings._ROUTE, resume_checkpoint=True))


def resume(s, turn, source, words, route, refs, data):
    sid = source.get("session_id") or "legacy"
    choices = list(pending(s, sid))
    if not choices or initiative._private(source):
        return "这个话题没有可安全续办的简报草稿。可以先查看每日简报或重新提出安排。"
    which = re.search(r"第([一二三四五12345])项", words)
    if len(choices) > 1 and not which:
        labels = [f"第{i}项 · {_clock(item[1][2])} 的新闻与气温简报" for i, item in enumerate(choices[:5],1)]
        return "有多项未确认的安排，请说「继续第几项」。\n" + "\n".join(labels)
    i = ("一二三四五12345".index(which[1]) % 5) if which else 0
    if i >= len(choices):
        return "没有这项待办。请重新核对编号。"
    _, (old, prior, draft) = choices[i]
    if draft["replacing"] != data.get("brief_turn"):
        return "原订阅已经变化，不能直接沿用草稿。请先查看每日简报。"
    refs.extend([old.id, *prior["source_ids"]])
    route["review_level"] = "plan"
    route["resumed_from"] = old.id
    block = capability_center.news_block(s, data)
    return v18_brief._draft(turn, source, refs, route, data, draft["minute"], draft["period"], None, None,
                            "我已重新核对订阅和权限。没有沿用上次的定位或保存许可。", block)
