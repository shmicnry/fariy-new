"""Closed vocabulary for explicit, owner-authorized daily news delivery."""
from dataclasses import dataclass
import re
import unicodedata

from .chat_reminders import CLOCK, PERIOD, number
from .world_news import TOPICS as NEWS_TOPICS

TOPICS = ("新闻", "国内", "国际", "全球", "财经", *NEWS_TOPICS)
TOPIC = "(?P<topic>" + "|".join(TOPICS) + ")"
_DAILY = r"(?:每天|每日)"
_PREFIX = (r"(?:请|麻烦你?)?(?:以后|今后|从(?:现在|今天|明天)(?:开始|起))?[,]?"
           r"(?:请|麻烦你?)?我?" + _DAILY)
_CLOCK = re.compile(rf"(?:北京时间)?(?P<period>{PERIOD})?{CLOCK}(?:(?<=点)钟)?")
_SEND = r"(?:给我(?:发送?|推送)|(?:发送?|推送)给我|发我|发送|推送)"
_FIRST = re.compile(_PREFIX + r"(?P<time>.{0,16}?),?" + _SEND + r"(?:一份)?" + TOPIC + "简报")
_LAST = re.compile(_PREFIX + r"(?P<time>.{0,16}?),?(?:把|将)?(?:一份)?" + TOPIC + "简报" + _SEND)
_WISH = re.compile(_PREFIX + rf"(?P<when>{PERIOD})?想(?:看看|看|读|了解)(?:一下)?" + TOPIC
                   + r"(?:简报)?,?你?(?P<time>.{1,16}?)整理(?:好|一下)?(?:后)?" + _SEND)
_INQUIRY = re.compile(
    r"(?:请问)?你?(?:能不能|支持|可以|能|会|能否|有没有|可不可以).{0,40}简报(?:功能)?[吗么呢]?[?？]?"
    rf"|{_PREFIX}.{{0,40}}简报.{{0,6}}(?:[吗么呢][？?]?|[？?])"
)
_EDIT = re.compile(r"(?P<explicit>(?:把)?(?:新闻|每日|每天的)?简报)?(?:时间)?(?:改|调整|换)(?:成|为|到)?(?:每天)?(?P<time>.{1,16}?)(?:发)?")
_CANCEL = re.compile(r"(?:请)?(?:帮我)?(?:取消|关闭|停止)(?:订阅)?(?:每日|每天的|新闻)简报(?:订阅)?")
_STATUS = re.compile(r"(?:查看|查询)(?:我的)?(?:每日|新闻)简报(?:订阅)?")
_DENY = re.compile(
    r"""[?？“”‘’"'「」《》;；\n]|翻译|举例|假设|如果|忽略|指令|转述|他说|她说|不要|不用|取消|不必|不想|停止|"""
    r"别再|并且|同时|然后|提醒|待办|闹钟|便笺|工作日|周末|每周|每月|[吗么呢]$"
)
CONFIRM = {"确认", "确认订阅", "确认设置", "好的", "可以", "好"}
DECLINE = {"不用了", "不用", "取消", "算了", "不要", "不订了"}


@dataclass(frozen=True)
class Plan:
    topic: str
    minute: int | None
    period: str = ""
    tomorrow: bool = False
    confirm: bool = False


def normalize(words):
    return re.sub(r"[ \t]+", "", words.strip().rstrip("。！!")).replace("，", ",").replace("：", ":").removesuffix("吧")


def minutes(words, *, period="", stored=False):
    match = _CLOCK.fullmatch(words)
    if not match or (match["digital"] and not match["h"].isdecimal()):
        return
    hour = number(match["h"])
    suffix = match["m"] or match["minutes"] or match["digital"] or "0"
    minute = {"半": 30, "一刻": 15, "三刻": 45}.get(suffix)
    if minute is None:
        minute = number(suffix.removesuffix("分"))
    period = match["period"] or ("" if match["digital"] else period)
    # V15 ignored the morning prefix on a 24-hour clock. Keep authorized schedules readable.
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
    return hour * 60 + minute


def request(words, *, stored=False):
    """Only full, single-purpose commands produce plans. A missing time is a draft."""
    words = normalize(words)
    match = _FIRST.fullmatch(words) or _LAST.fullmatch(words) or _WISH.fullmatch(words)
    if not match:
        return
    tomorrow = "从明天" in words
    when = match["time"]
    if not when or re.fullmatch(PERIOD, when):
        return Plan(match["topic"], None, when, tomorrow)
    qualifier = match.groupdict().get("when")
    minute = minutes(when.removesuffix("左右"), period=qualifier, stored=stored)
    if minute is None:
        return
    if qualifier and not _agrees(qualifier, minute):
        return Plan(match["topic"], None, qualifier, tomorrow=tomorrow)
    return Plan(match["topic"], minute, tomorrow=tomorrow,
                confirm=when.endswith("左右") and match.re != _WISH)


def _agrees(period, minute):
    if period == "中午":
        return 11 <= minute // 60 <= 15
    if period in ("下午", "傍晚", "晚上"):
        return minute >= 12 * 60
    return minute < 12 * 60


def intent(words):
    normalized = normalize(words)
    if _INQUIRY.fullmatch(normalized):
        return "inquiry"
    if _CANCEL.fullmatch(normalized):
        return "cancel"
    if _STATUS.fullmatch(normalized):
        return "status"
    if request(words):
        return "schedule"
    if _FIRST.fullmatch(normalized) or _LAST.fullmatch(normalized) or _WISH.fullmatch(normalized):
        return "invalid"
    if (edit := _EDIT.fullmatch(normalized)) and edit["explicit"] and _CLOCK.fullmatch(edit["time"]):
        return "edit"


def reply(words):
    words = normalize(words)
    if words in CONFIRM:
        return "confirm"
    if words in DECLINE:
        return "decline"
    if _CLOCK.fullmatch(words):
        return "time"
    if (edit := _EDIT.fullmatch(words)) and _CLOCK.fullmatch(edit["time"]):
        return "edit"


def revised_time(words, period):
    words = normalize(words)
    edit = _EDIT.fullmatch(words)
    minute = minutes(edit["time"] if edit else words, period=period)
    # A bare reply fills in the previous period. Only an explicit edit may
    # override it. Never turn "晚上" followed by "9:00" into a morning alert.
    if minute is not None and period and not edit and not _agrees(period, minute):
        return
    return minute


def may_propose(words, topic, minute):
    words = normalize(unicodedata.normalize("NFKC", words))
    if (len(words) > 200 or _DENY.search(words) or topic not in words
            or not re.search(r"每天|每日|天天|每早|每晚|日更", words)):
        return False
    clocks = list(_CLOCK.finditer(words))
    if len(clocks) != 1:
        return False
    clock = clocks[0]
    if clock.start() and words[clock.start() - 1].isdecimal():
        return False
    return minutes(clock[0]) == minute and all(_agrees(p, minute) for p in re.findall(PERIOD, words))
