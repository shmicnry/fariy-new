"""Explicit owner subscriptions. Public feeds never receive the selected topic."""
import json
import re
from datetime import datetime

from . import home, initiative, outlook, world_news
from .chat_reminders import CLOCK, PERIOD, number
from .store import Record

_TOPICS = ("新闻", "国内", "国际", "全球", "财经", *world_news.TOPICS)
_TOPIC = "(?P<topic>" + "|".join(_TOPICS) + ")"
_READ = re.compile(r"(?:请)?(?:给我|帮我整理|看看|查看)?(?:一份)?(?:今天的?|最近的?)?" + _TOPIC + "简报")
_PREFIX = r"(?:(?:请|麻烦你?)?(?:以后|今后|从现在起)[,，]?[ \t]*)?(?:请|麻烦你?)?(?:每天|每日)"
_DAILY = re.compile(_PREFIX + r"(.{1,40})简报")
_INQUIRY = re.compile(
    r"(?:请问)?你?(?:能不能|支持|可以|能|会|能否|有没有|可不可以).{0,40}简报(?:功能)?[吗么呢]?[?？]?"
    rf"|{_PREFIX}.{{0,40}}简报(?:(?:可以|行|好)?吗[？?]?|[？?])"
)
_DELIVERY = re.compile(
    rf"[ \t]*(?:北京时间)?(?P<period>{PERIOD})?[ \t]*{CLOCK}(?:(?<=点)钟)?[,，]?[ \t]*"
    r"(?:给我(?:发送?|推送)|(?:发送?|推送)给我|发送|推送)(?:一份)?" + _TOPIC
)
_CANCEL = ("取消每日简报", "关闭每日简报", "停止每日简报")
_STATUS = "查看每日简报"


def matches(words):
    return (words in (*_CANCEL, _STATUS) or _READ.fullmatch(words)
            or _DAILY.fullmatch(words) or _INQUIRY.fullmatch(words))


def _daily(words, *, stored=False):
    """Only an explicit delivery command can create or reactivate a subscription."""
    daily = _DAILY.fullmatch(words.strip().rstrip("。！!"))
    match = daily and _DELIVERY.fullmatch(re.sub(r"[ \t]+(?=[点时])", "", daily[1].replace("：", ":")))
    if not match or (match["digital"] and not match["h"].isdecimal()):
        return
    # Daily subscriptions accept an unqualified 24-hour clock ("每天9点" is 09:00).
    hour = number(match["h"])
    suffix = match["m"] or match["minutes"] or match["digital"] or "0"
    minute = {"半": 30, "一刻": 15, "三刻": 45}.get(suffix)
    if minute is None:
        minute = number(suffix.removesuffix("分"))
    period = match["period"]
    # Already authorized V15 subscriptions ignored a morning prefix on 24-hour times.
    if stored and period in ("早上", "上午"):
        period = None
    if (hour > 23 or minute > 59 or (period and not 1 <= hour <= 12)
            or (period == "中午" and 3 < hour < 11)):
        return
    if period in ("下午", "傍晚", "晚上") and hour < 12:
        hour += 12
    elif period in ("凌晨", "晚上") and hour == 12:
        hour = 0
    elif period == "中午" and hour <= 3:
        hour += 12
    return hour * 60 + minute, match["topic"]


def relevant(item, topic):
    return (topic == "新闻" or item["topic"] == topic or (topic == "财经" and item["topic"] == "经济")
            or (topic in ("国际", "全球") and item["section"] == "world")
            or (topic == "国内" and item["section"] == "domestic"))


def _articles(s, at, topic, *, daily=False):
    info = outlook._state(s, at)
    rows = []
    for item in sorted(info["articles"], key=lambda a: a["published_at"], reverse=True):
        if daily and (at - datetime.fromisoformat(item["published_at"])).total_seconds() >= 86400:
            continue
        if relevant(item, topic):
            rows.append(item)
    return rows[:5], info["status"]


def _render(topic, rows):
    lines = [f"{topic}简报 · {len(rows)} 条报道标题，尚未独立核实。"]
    for item in rows:
        date = item["published_at"][:16].replace("T", " ")
        lines.append(f'{item["title"]}\n{date} · {item["source"]} · {item["topic"]}\n{item["url"]}')
    return "\n\n".join(lines)


def _subscription(s, data):
    rid = data.get("brief_turn")
    if not rid or not data.get("news_enabled"):
        return
    origin = s.get(Record, rid)
    request = initiative.eligible_owner_statement(s, origin, initiative._suppressed(s), allow_brief=True)
    if not request or not request.get("model_route", {}).get("daily_brief"):
        return
    if schedule := _daily(request["text"], stored=True):
        return origin, *schedule


def handle(db, s, turn, words, route):
    """Run under finish_turn's owner lock, atomically with the receipt."""
    route["brief_request"] = True
    if _INQUIRY.fullmatch(words):
        return ("可以按北京时间订阅每日简报。开启主动联系和公开新闻阅读后，"
                "发「每天09:00给我发新闻简报」就能订阅。这次未设置或修改订阅。")
    if read := _READ.fullmatch(words):
        rows, status = _articles(s, outlook._now(), read[1])
        return _render(read[1], rows) if rows else f"暂无符合条件的{read[1]}简报。{status}"
    row = outlook._row(s)
    data = outlook._data(row)
    if words in _CANCEL:
        if data.pop("brief_turn", None):
            outlook._save(db, s, row, data)
        return "已取消每日简报。"
    if words == _STATUS:
        active = _subscription(s, data)
        if not active:
            return "未设置每日简报。"
        _, minute, topic = active
        return f"每天北京时间 {minute // 60:02}:{minute % 60:02} 的{topic}简报。发送「取消每日简报」可关闭。"
    schedule = _daily(words)
    if not schedule:
        return "本次未设置。请用北京时间，例如「每天08:30给我发科技简报」。"
    minute, topic = schedule
    prefs = home.preferences(s)[0]
    if (not initiative._prefs(s)["enabled"] or outlook._paused(s, prefs)
            or not outlook._news_allowed(s, prefs, data) or not world_news.available(outlook._hosts(s))):
        return "主动联系或公开新闻阅读未开启，或相关权限已暂停。未设置每日简报。"
    source = json.loads(turn.payload)
    sid = source.get("session_id") or "legacy"
    session = s.get(Record, sid)
    if (initiative._private(source) or (session and initiative._private(json.loads(session.payload)))
            or not initiative._live_refs(s, source["source_ids"], initiative._suppressed(s))):
        return "当前话题不允许主动联系，未设置每日简报。"
    route["daily_brief"] = True
    data["brief_turn"] = turn.id
    outlook._save(db, s, row, data)
    return (f"已设置每天北京时间 {minute // 60:02}:{minute % 60:02} 的{topic}简报，替换之前的订阅。"
            "只在之后两小时内空闲且有新报道时发到本话题，遵守静默和联系额度。发「取消每日简报」可关闭。")


def preferred_topic(s, data):
    if data.get("brief_turn") and initiative._prefs(s)["enabled"]:
        if active := _subscription(s, data):
            return active[2]


def due(s, current):
    data = outlook._data(outlook._row(s))
    active = _subscription(s, data)
    if not active:
        return
    origin, minute, topic = active
    local = current.astimezone(initiative.ZONE)
    if not 0 <= local.hour * 60 + local.minute - minute < 120:
        return
    key = f"news_brief:{local.date()}"
    if not initiative._unused(s, key):
        return
    rows, _ = _articles(s, current, topic, daily=True)
    if rows:
        return origin, dict(key=key, trigger="news_brief", source_id=origin.id, refs=[],
                            reason="按你设置的每日简报整理。", reply=_render(topic, rows))


def live(s, payload, at):
    active = _subscription(s, outlook._data(outlook._row(s)))
    if not active or active[0].id != payload["model_route"]["source_turn_id"]:
        return False
    rows, _ = _articles(s, at, active[2], daily=True)
    return bool(rows and payload["reply"] == _render(active[2], rows))
