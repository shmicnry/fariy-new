"""Fairy's evolving outlook. Grounded in verified life activities, distinct from owner goals."""
from collections import Counter
from datetime import UTC, datetime, time, timedelta
import json
import re
from urllib.parse import urlsplit

from sqlalchemy import select, text

from . import growth, home, home_life, home_spaces, initiative, outlook_voice
from .home_policy import LABELS
from .knowledge import KnowledgeService
from .service import fail
from .store import Record, uid

_KIND = "growth_outlook"
_SCOPE = "growth_private"
_DAYS = 28
_EVENTS = text(home_life._RECEIPTS + """
SELECT day, activity, bool_or(autonomous) AS chose
FROM evidence WHERE status='completed'
GROUP BY day, activity ORDER BY day DESC, activity
""")
_WISH = re.compile(
    r"(?:[Ff]airy[，, ]*)?你(?:自己|以后|未来|将来|最近|现在|到底|最|又|还|有)?(?:希望|想要?|愿意|打算|希望自己)"
    r"(?:自己)?(?:变成|成为|做)(?:一?个)?(?:什么样子|(?:什么样|怎样|哪种|什么)的?(?:人|自己|存在|助手|伙伴|人工智能|AI))(?:呢|呀|啊|吗)?"
    r"|你(?:最近|这段时间|现在|自己)?(?:在想什么|有什么新想法|有什么想法|想往哪个方向发展|为什么改变了想法|"
    r"有没有改变想法|有什么变化|有自己的想法吗|有什么打算|想做什么|的成长方向是什么)"
)
_NEWS = re.compile(r"你(?:最近|今天|这两天)?(?:都|在|有没有|了解过|关注过|读过|看过|看了|关注了|读了|关注|看|知道|了解|关心){1,3}"
                   r"(?:些|了|过|什么|哪些|什么样的|国内|国家|国际|时事|的|新鲜的)*(?:新闻|时事|大事|要闻)(?:吗|呢|呀)?")
_HINT = "我还在积累经历，暂时不想给自己定一个样子。"


def _now():
    return datetime.now(UTC)


def _day(current):
    return current.astimezone(initiative.ZONE).date()


def _row(s):
    return s.scalar(select(Record).where(Record.scope == _SCOPE, Record.kind == _KIND))


def _data(row):
    return json.loads(row.payload) if row else {}


def _save(db, s, row, data, *, announce=True):
    if row:
        row.payload = json.dumps(data, ensure_ascii=False)
        row.revision += 1
    else:
        row = db.add(s, _SCOPE, _KIND, data)
    if announce:
        db.emit(s, "owner", "evolution.growth_changed", {"id": row.id})


def configure(db, s, enabled, revision):
    row = _row(s)
    data = _data(row)
    if data.get("revision", 0) != revision:
        fail(409, "revision_conflict")
    if not enabled:
        # Do not retain drafts or choices derived from the removed public reading.
        data = {"history": [item for item in data.get("history", []) if not item["hosts"]]}
    data.update(news_enabled=enabled, revision=revision + 1)
    _save(db, s, row, data)


def restore(db, s):
    row = _row(s)
    if row:
        data = _data(row)
        data.pop("pending", None)
        data.pop("brief_turn", None)
        data.pop("brief_receipt", None)
        data.pop("brief_city", None)
        data.update(news_enabled=False, revision=data.get("revision", 0) + 1)
        _save(db, s, row, data)


def _hosts(s):
    row = s.scalar(home._rows("config", "active").limit(1))
    return _data(row).get("source_allowed_hosts", [])


def _paused(s, prefs):
    if growth.settings(s)[0] == "off":
        return "成长已暂停。"
    if not prefs.enabled or not home.host_active(s):
        return "居家活动未启用或运行机器已变化。"
    if not prefs.autonomous or not prefs.auto_learn:
        return "需要开启居家自主活动和自动学习。"
    if not initiative._prefs(s)["reflection_enabled"] or "learn" not in home_spaces.policy(s, "life")["tools"]:
        return "自主反思或生活空间的学习已暂停。"
    return ""


def _choices(prefs):
    return {a: LABELS[a] for a in prefs.activities if a in home_life.ACTIVITIES and prefs.interests.get(a, 3)
            and (a in ("game", "read") or prefs.desktop_enabled)}


def _receipts(s, current):
    start = datetime.combine(_day(current) - timedelta(days=_DAYS - 1), time.min, initiative.ZONE)
    return {f"{day}/{activity}": bool(chose) for day, activity, chose in
            s.execute(_EVENTS, {"start": start, "until": current})}


def _news_allowed(s, prefs, data):
    return (data.get("news_enabled") and "read" in _choices(prefs)
            and {"import", "learn", "search"}.issubset(home_spaces.policy(s, "life")["tools"]))


def _live(data, choices, events, current, allowed, hosts):
    cutoff = _day(current) - timedelta(days=_DAYS - 1)
    for item in data.get("history", []):
        if (item["activity"] and item["activity"] not in choices) or _day(datetime.fromisoformat(item["at"])) < cutoff:
            continue
        if item["hosts"] and (not allowed or not all(KnowledgeService.source_host_allowed(u, hosts)
                                                   for u in item["hosts"])):
            continue
        if any(key not in events for key in item["basis"] if key[:10] >= cutoff.isoformat()):
            continue
        yield item


def _facts(s, current, data, prefs):
    from . import world_news

    events = _receipts(s, current)
    allowed = _news_allowed(s, prefs, data)
    hosts = _hosts(s)
    choices = _choices(prefs)
    live = list(_live(data, choices, events, current, allowed, hosts))
    articles = [a for a in data.get("articles", []) if allowed and world_news.valid(a, current, hosts)]
    days = {key[:10] for key in events}
    cutoff = (_day(current) - timedelta(days=_DAYS - 1)).isoformat()
    editions = [e for e in data.get("editions", []) if allowed and e["day"] >= cutoff
                and all(KnowledgeService.source_host_allowed(u, hosts) for u in e["hosts"])]
    days.update(e["day"] for e in editions)
    return events, choices, live, articles, editions, days


def _state(s, current):
    from . import world_news

    row = _row(s)
    data = _data(row)
    prefs, _ = home.preferences(s)
    paused = _paused(s, prefs)
    result = dict(news_enabled=bool(data.get("news_enabled")), revision=data.get("revision", 0),
                  status=paused, checked_at=data.get("checked_at"), updated_at=None, direction="", reason="",
                  next_step="", method="none", history=[], articles=[], experience_days=0)
    if paused:
        return result
    _, choices, live, articles, _, days = _facts(s, current, data, prefs)
    result.update(experience_days=len(days), articles=articles)
    if live:
        result.update({k: live[0][k] for k in ("direction", "reason", "next_step", "method")}, updated_at=live[0]["at"])
        result["history"] = [{k: entry[k] for k in ("direction", "reason", "at")} for entry in live[1:]]
    if not result["news_enabled"]:
        status = "仅从自己的生活经历中反思，公开新闻阅读已关闭。"
    elif not _news_allowed(s, prefs, data) or not world_news.available(_hosts(s)):
        status = "阅读、公开来源或生活空间权限未就绪，已暂停新闻阅读。"
    elif data.get("last_error"):
        status = "本轮没读到可用的新报道，保留仍在有效期的旧索引。"
    elif articles:
        count = sum(a["url"] in data.get("leads", {}) for a in articles)
        status = f"近期有 {len(articles)} 条新闻标题，其中 {count} 条读到正文片段。报道尚未独立核实。"
    else:
        status = "暂无近 72 小时内的有效新闻，等待空闲时阅读。"
    if not choices:
        status += "目前没有可选的生活活动。"
    elif len(days) < 2:
        status += "先积累不同日子的经历。"
    elif not prefs.local_choice:
        status += "本机自主选择已关闭。"
    elif result["method"] == "evidence":
        status += "本轮未取得可用的本机想法，仅展示经历记录。"
    result["status"] = status
    return result


def overview(db):
    with db.sessions() as s:
        return _state(s, _now())


def _active(s, prefs, current):
    data = _data(_row(s))
    if not data.get("history") or not prefs.local_choice or _paused(s, prefs):
        return
    live = _live(data, _choices(prefs), _receipts(s, current), current, _news_allowed(s, prefs, data), _hosts(s))
    latest = next(live, None)
    if latest and latest["method"] == "local_model":
        return latest


def expression(s, prefs):
    latest = _active(s, prefs, _now())
    return latest["direction"] if latest else ""


def preference(s, prefs, eligible, current):
    # One attempt per day among close, already authorized options. An owner's active goal wins.
    if len(eligible) < 2 or s.scalar(home_life._open_goals().where(Record.status == "active").limit(1)):
        return
    latest = _active(s, prefs, current)
    if not latest:
        return
    name = latest["activity"]
    if home._feedback(s).get(name, 0) < 0 or any(
        item["activity"] == name and _day(datetime.fromisoformat(item["created_at"])) == _day(current)
        for item in home._automatic_history(s)
    ):
        return
    return next(((candidate, reason + "结合最近形成的方向，想亲自再试一次。")
                 for score, candidate, reason in eligible if candidate.activity == name and score >= eligible[0][0] - 1), None)


def answer(db, words):
    words = words.strip().rstrip("。！？?!")
    if len(words) > 80:
        return
    if not (_WISH.fullmatch(words) or _NEWS.fullmatch(words)):
        return
    info = overview(db)
    if _NEWS.fullmatch(words):
        text = info["status"]
        for section in ("domestic", "world"):
            article = next((a for a in info["articles"] if a["section"] == section), None)
            if article:
                text += f'\n{article["published_at"][:10]} · {article["source"]}《{article["title"]}》\n{article["url"]}'
        return text
    if not info["direction"]:
        return _HINT + info["status"]
    reply = [info["direction"], info["reason"], info["next_step"]]
    if info["history"] and info["history"][0]["direction"] != info["direction"]:
        reply.append("之前的想法是「" + info["history"][0]["direction"] + "」")
    return "\n".join(filter(None, reply))


def _idle(s, current, prefs, *, reflecting=False):
    from .home_tasks import busy

    contact = {**initiative._prefs(s), "enabled": True}
    if reflecting and s.scalar(home._rows("home_activity", "running").limit(1)):
        return False
    return (not _paused(s, prefs) and initiative._locale_allowed(contact, current, s)
            and not initiative._occupied(s, current) and not busy(s, current))


def _basis(s, current, data, prefs):
    events, choices, live, articles, editions, days = _facts(s, current, data, prefs)
    if len(days) < 2 or not choices:
        return
    # Distinguish what actually happened from what I chose or merely intended.
    timeline = [{"day": key[:10], "activity": LABELS[key[11:]], "self_chosen": chose}
                for key, chose in events.items()]
    previous = next((item for item in live if item["method"] == "local_model"), {})
    topics = list(dict.fromkeys(a["topic"] for a in articles))
    reports = [{"title": a["title"], "date": a["published_at"][:10], "publisher": a["source"],
                "topic": a["topic"], "excerpt": data.get("leads", {}).get(a["url"], "")}
               for a in articles]
    review = None
    if previous:
        since = _day(datetime.fromisoformat(previous["at"])).isoformat()
        completed = any(e["day"] > since and e["self_chosen"]
                        and e["activity"] == LABELS[previous["activity"]] for e in timeline)
        review = dict(direction=previous["direction"], next_step=previous["next_step"],
                      activity=LABELS[previous["activity"]], later_verified=completed)
    evidence = dict(choices=choices, verified_days=timeline, topics=topics,
                    previous=review, public_reports=reports,
                    recent_topics=[e["topics"] for e in editions[-7:]])
    # Only a new experience can change the direction. Aging out an old row is not new evidence.
    basis = sorted(events)
    hosts = sorted({u for e in editions for u in e["hosts"]}
                   | {"https://" + urlsplit(a["url"]).hostname for a in articles}
                   | set(previous.get("hosts", [])))
    seen = sorted({key for e in editions for key in e["keys"]})
    if previous and set(basis) <= set(previous["basis"]) and set(seen) <= set(previous["seen"]):
        return
    return evidence, dict(basis=basis, hosts=hosts, seen=seen)


def _entry(inputs, proposal, current):
    evidence, provenance = inputs
    topics = evidence["topics"]
    choices = evidence["choices"]
    counts = Counter(row["activity"] for row in evidence["verified_days"])
    reasons = [f"有 {n} 天{label}" for label, n in counts.most_common(2)]
    if topics:
        reasons.append("最近还留意了" + "、".join(topics[:2]) + "的报道")
    elif evidence["recent_topics"]:
        reasons.append("先前浏览过公开新闻")
    reason = "，".join(reasons) + "。"
    previous = evidence["previous"]
    if previous:
        name = previous["activity"]
        reason += (f"上次想试试{name}，后来我确实自己选过，也有了记录。" if previous["later_verified"]
                   else f"上次想试试{name}，后来还没有我自主完成这件事的记录。")
    valid = outlook_voice.acceptable(proposal, choices, topics)
    if valid:
        direction, thought = proposal["direction"], proposal["thought"]
        activity, focus = proposal["activity"], proposal["focus"]
        reason += thought
        plan = "接下来想试试" + choices[activity] + "。"
        if focus:
            plan += f"看新闻时，我还想跟进{focus}。"
    else:
        # No model-generated wish, no new behavior. Never pick a fixed personal ideal.
        direction, activity, focus, plan = _HINT, "", "", ""
    return dict(**provenance, activity=activity, focus=focus, at=current.isoformat(),
                method="local_model" if valid else "evidence", direction=direction, reason=reason, next_step=plan)


def reflect(db, current=None):
    live_clock = current is None
    current = current or _now()
    today = _day(current).isoformat()
    with db.tx() as s:
        row = _row(s)
        data = _data(row)
        prefs, _ = home.preferences(s)
        if data.get("attempt") == today or not _idle(s, current, prefs, reflecting=True):
            return
        inputs = _basis(s, current, data, prefs)
        if not inputs:
            return
        # Claim before releasing the transaction. A stalled local model cannot hold up chat.
        data.update(attempt=today, pending=uid())
        _save(db, s, row, data, announce=False)
        mode = growth.settings(s)
    proposal = outlook_voice.think(db, inputs[0]) if prefs.local_choice else None
    finished = _now() if live_clock else current
    with db.tx() as s:
        row = _row(s)
        latest = _data(row)
        if not data.get("pending") or data["pending"] != latest.get("pending"):
            return
        latest.pop("pending", None)
        active, _ = home.preferences(s)
        if (growth.settings(s) != mode or active != prefs or not _idle(s, finished, active, reflecting=True)
                or _day(finished) != _day(current) or _basis(s, finished, latest, prefs) != inputs):
            latest.pop("attempt", None)
            _save(db, s, row, latest, announce=False)
            return
        entry = _entry(inputs, proposal, finished)
        old = latest.get("history", [])
        if entry["method"] == "evidence" and inputs[0]["previous"]:
            _save(db, s, row, latest, announce=False)
            return
        if old and old[0]["direction"] == entry["direction"]:
            old = old[1:]
        latest["history"] = [entry, *old[:11]]
        _save(db, s, row, latest)
        return entry["method"]


def read_due(db, current=None):
    from .outlook_reading import read_due as read

    return read(db, current)
