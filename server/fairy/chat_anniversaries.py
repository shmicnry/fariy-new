"""Resolve an explicitly requested birthday or anniversary against the owner's calendar."""
import re
from dataclasses import replace
from datetime import date, datetime, timedelta

from . import expression as feedback_text
from .chat_reminders import (
    CANCEL, CLOCK, CONFIRM, NUM, PERIOD, REFERENCE, check_time, clarify_time, clarification_options, local_zone, number,
)


START = re.compile(
    r"^(?:请|麻烦)?(?:你)?(?:能不能|可以|能否)?(?:帮我|给我|替我)?"
    r"(?:添加|设置|记录|记一下|记下|记|新建|创建|加|设)(?:一?[个条张])?"
)
DAY = re.compile(rf"今天|明天|后天|\d{{4}}-\d{{1,2}}-\d{{1,2}}|"
                 rf"(?:(?P<year>\d{{4}}|[零〇一二三四五六七八九]{{4}})年)?(?P<month>{NUM})月(?P<day>{NUM})[日号]")
TIME = re.compile(rf"{PERIOD}?(?:{CLOCK})钟?|{PERIOD}")
NEGATED = re.compile(
    r"(?:不要|别|不用|无需|不必|不需要|不)(?:再|给我|设置?|定时|每年|重复)?提醒"
    r"|取消|翻译|解释|这句话|她说|他说|我说|假如|假设|如果|有人说|别人说|[「」“”]"
)
ONCE = re.compile(r"(?:只|仅)(?:提醒我?)?(?:这|此)?一次|不重复")
IGNORED = " ,:、。"


def _next_day(word, current, yearly):
    """An omitted year means the next real occurrence, including the next leap day."""
    if word in ("今天", "明天", "后天"):
        return current + timedelta(days={"今天": 0, "明天": 1, "后天": 2}[word])
    if "-" in word:
        year, month, day = map(int, word.split("-"))
    else:
        match = DAY.fullmatch(word)
        year = number(match["year"]) if match["year"] else None
        month, day = number(match["month"]), number(match["day"])
    if year is not None:
        fixed = date(year, month, day)
        if not yearly or fixed >= current:
            return fixed
    for candidate in range(current.year, min(10000, current.year + 9)):
        try:
            target = date(candidate, month, day)
        except ValueError:
            continue
        if target >= current:
            return target
    return None


def _parts(words):
    day = DAY.search(words)
    rest = DAY.sub("", words)
    clock = TIME.search(rest)
    title = TIME.sub("", rest)
    title = re.sub(r"(?:请|记得|再)?提醒我(?:一下)?|(?:每年|年年)的?", "", title).strip(IGNORED)
    title = title.removeprefix("是").strip(IGNORED).removesuffix("是").strip(IGNORED)
    return day[0] if day else "", clock[0].removesuffix("钟") if clock else "", title


def create_if_requested(service, turn, words, timezone_name):
    if not re.search("纪念日|生日(?!礼物|蛋糕|派对|快乐|贺卡|祝福|聚会)", words) or NEGATED.search(words):
        return None
    start = START.match(words)
    assign = re.fullmatch(r"(?:请|麻烦)?(?:帮我|给我)?把(.+?)(?:设为|记为|记作|设成)(.+)", words)
    if start:
        words = words[start.end():].lstrip(IGNORED)
        if words.startswith(("待办", "闹钟", "便笺", "便签", "笔记")):
            return None
    elif assign:
        words = assign[1] + "," + assign[2]
    elif not re.match(r"^(?:纪念日|生日)[,：:、\s]", words):
        yearly_request = re.match(r"^(?:(?:请|帮我)?提醒我)?(?:每年|年年)", words) and "提醒我" in words
        dated_request = (re.match(r"^[^,]{1,16}(?:生日|纪念日)(?:是|在|,)", words) and DAY.search(words)
                         and re.search(r"提醒我(?:一下)?$", words))
        if not (yearly_request or dated_request):
            return None
    repeat = "每年" in words or "年年" in words
    once = ONCE.search(words)
    if repeat and once:
        return service.finish_turn(turn["id"], text="要每年提醒，还是只提醒一次？请和日期一起再告诉我。")
    yearly = repeat or ("生日" in words and not once)
    words = ONCE.sub("", words)
    words = re.sub(r"^纪念日(?:卡片?|提醒)?", "", words).lstrip(IGNORED)
    if words.startswith("生日"):
        words = re.sub(r"^生日(?:提醒)?[,：:、\s]*", "", words) + "生日"
    day, clock, title = _parts(words)
    if "农历" in words or "阴历" in words:
        day = ""
        title = re.split("农历|阴历", title)[0].rstrip(IGNORED)
    if len(DAY.findall(words)) > 1 or len(TIME.findall(DAY.sub("", words))) > 1:
        return service.finish_turn(turn["id"], text="有几个不同的时间，我还没建卡。请一次告诉我一个纪念日和时间。")
    return _finish(service, turn, timezone_name, title, day, clock, yearly)


def continue_draft(service, turn, phrase, previous, draft_id):
    if phrase in CANCEL or phrase in ("取消纪念日", "不记了"):
        return service.finish_turn(turn["id"], text="好，这次不建纪念日卡了。",
                                   reminder={"state": "cancelled", "subtype": "anniversary"},
                                   reminder_draft_id=draft_id)
    if NEGATED.search(phrase) or re.search("[?？吗]", phrase):
        return None
    day, clock, title = _parts(phrase.removeprefix("改到").rstrip("吧"))
    if title and (previous["title"] or title in CONFIRM | REFERENCE or not re.fullmatch(r"[^,。]{2,60}", title)
                  or re.match("为什么|你|怎么|今天|不要|别|算了|不用|谢谢", title)):
        return None
    if not (day or clock or title):
        return None
    if clock:
        clock = clarify_time(previous["clock"], clock) or clock
    return _finish(service, turn, previous["timezone"], title or previous["title"], day or previous["day"],
                   clock or previous["clock"], previous["repeat_yearly"], draft_id)


def _finish(service, turn, timezone_name, title, day, clock, yearly, draft_id=None):
    zone = local_zone(timezone_name)
    if not zone:
        return service.finish_turn(turn["id"], text=feedback_text.ZONE)
    now = datetime.fromisoformat(turn["created_at"]).astimezone(zone)
    try:
        calendar_day = _next_day(day, now.date(), yearly) if day else None
    except ValueError:
        calendar_day = None
    reminder = {"subtype": "anniversary", "title": title, "timezone": zone.key, "repeat_yearly": yearly}
    options = []
    reply = feedback_text.Gap.from_checks("uncreated", "纪念日", {
        "公历日期": bool(calendar_day), "纪念日名称": bool(title), "160 字以内的名称": len(title) <= 160,
    })
    if len(title) > 160:
        return service.finish_turn(turn["id"], text=replace(reply, resend="纪念日安排"))
    if not reply:
        expression = f"{calendar_day}{clock or '09:00'}"
        due, reply = check_time(expression, now)
        if due:
            reminder.update(state="created", remind_at=due.isoformat())
            repeat = "每年提醒你" if yearly else "提醒你一次"
            label = "北京时间" if zone.key == "Asia/Shanghai" else zone.key
            reply = f"记下了「{title}」，{repeat}。下次是 {due:%Y年%m月%d日 %H:%M}（{label}）。"
            return service.finish_turn(turn["id"], text=reply, reminder=reminder, reminder_draft_id=draft_id)
        reply = replace(reply, subject="纪念日")
        options = clarification_options(expression, now)
    reminder.update(state="pending", day=day, clock=clock, options=options)
    return service.finish_turn(turn["id"], text=reply, reminder=reminder, reminder_draft_id=draft_id)
