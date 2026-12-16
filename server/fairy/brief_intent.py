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
    r"别再|并且|同时|然后|提醒|待办|闹钟|便笺|工作日|周末|每周|每月|天气|气温|温度|定位|[吗么呢]$"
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


# Combined subscriptions still require a full owner command, never a keyword hit.
_NEWS = (r"(?:(?:国内外|国内(?:和|与|、)国际)的?)?"
         r"(?:大事新闻|重大新闻|新闻大事|新闻|大事|要闻)(?:简报)?")
_WEATHER = (r"(?P<place>[一-鿿]{2,12}?)?的?(?:气温|温度|天气(?:预报)?)(?:情况)?")
_CONTENT = _NEWS + r",?(?:以及|还有|和|与|及|加上|、|,)" + _WEATHER
_MIXED = re.compile(_PREFIX + r"(?P<time>.{0,16}?),?(?:" + _SEND + r"|给我|(?:给我)?播报)(?:一份)?" + _CONTENT)
_DETAIL = re.compile(r"(?:是|我说的是|我要的是|我指的是)?" + _CONTENT
                     + r"(?:[。,]?(?:至于)?我所在的城市,?你定位获取我(?:的)?手机位置)?")
_LOCAL = re.compile(r"我(?:的)?(?:所在地|当前位置|位置|当前城市|这里|这边|所在(?:的)?城市|所在位置)"
                    r"|当地|本地|当前城市|本次城市|当前位置|所在地|这里|附近")
CANCEL_DRAFT = {"取消", "取消本次订阅", "不订阅", "不订了", "取消本次设置", "取消本次简报设置"}
_SAVE_CITY = re.compile(r"(?:确认|同意)(?:为订阅)?保存(?P<city>[一-鿿]{2,12}?)(?:用于|用来|并)(?:每日简报)?订阅")
_CHANGE_CITY = re.compile(r"(?:把)?(?:每日简报|简报)?(?:的)?城市(?:改成|改为|换成|用|是)(?P<city>[一-鿿]{2,12})")
_NO_CITY = {"不要定位", "不用定位", "拒绝定位", "不允许定位", "不保存", "不要保存", "不保存城市"}


_LATIN = r"[A-Za-zÀ-ÖØ-öø-ÿĀ-ž]"
_CITY_NAME = re.compile(rf"[一-鿿]{{2,12}}|{_LATIN}{{2,20}}(?:[ '-]{_LATIN}{{1,20}}){{0,2}}")
_NON_CITY = re.compile(
    r"[我你市省区县村街路巷弄号楼栋幢院室层]|乡$|镇$|大道|胡同|社区|单元|花园|公寓|大厦|广场|别墅|园区"
    r"|位置|定位|附近|地址|不要|不用|拒绝|保存|取消|提醒|订阅|气温|天气|温度|查询|发送|资料|这里|当前|本次"
    r"|\b(?:street|st|road|rd|avenue|ave|lane|ln|drive|dr|boulevard|blvd|highway|way|district|county|"
    r"apartment|apt|floor|unit|suite|building|block|house|room)\b", re.I,
)


def city_name(value):
    """Reject local references, addresses and instructions before sending a place to a provider."""
    from .chat_search import PRIVATE

    if not isinstance(value, str) or _LOCAL.fullmatch(value):
        return
    value = value.removesuffix("市")
    if _CITY_NAME.fullmatch(value) and not PRIVATE.search(value) and not _NON_CITY.search(value):
        return value


def weather_command(words):
    """Return an unprivileged plan and candidate place. No default city."""
    match = _MIXED.fullmatch(words) or _DETAIL.fullmatch(words)
    if not match:
        return
    when = match.groupdict().get("time", "")
    if when and not (_CLOCK.fullmatch(when.removesuffix("左右")) or re.fullmatch(PERIOD, when)):
        return
    period = when if re.fullmatch(PERIOD, when) else ""
    place = match["place"]
    city = city_name(place)
    if place and not city and not _LOCAL.fullmatch(place):
        return
    plan = Plan("新闻", minutes(when.removesuffix("左右")), period, "从明天" in words, confirm=True)
    return plan, city, match.re is _DETAIL


def weather_reply(words):
    from .chat_search import CITIES
    from .device_location import asks_city_only

    if words in {"继续设置简报", "继续订阅简报", "继续设置每日简报"}:
        return "resume", None
    # Follow the phone's city-only grammar, leaving independent questions
    # such as "我在哪个城市" to the ordinary one-turn location handler.
    if words == "使用手机定位" or (asks_city_only(words) and not re.search("哪|什么城市", words)):
        return "once" if "仅获取本次城市" in words else "locate", None
    if words in _NO_CITY:
        return "manual", None
    if words in DECLINE or words in CANCEL_DRAFT:
        return "decline", None
    if match := _SAVE_CITY.fullmatch(words):
        target = match["city"]
        return "save", None if target in ("城市", "当前城市", "该城市", "这个城市", "本次城市") else target.removesuffix("市")
    if words in {"确认保存", "同意保存", "确认保存城市", "同意保存城市", "确认保存并订阅"}:
        return "save", None
    if match := _CHANGE_CITY.fullmatch(words):
        return "change_city", city_name(match["city"])
    if answer := reply(words):
        return answer, None
    city = city_name(words)
    if city and (city in CITIES or words.endswith("市")):
        return "city", city
