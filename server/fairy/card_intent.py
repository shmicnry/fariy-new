"""Extract clear first-person commitments without giving the model write access."""

import re
import unicodedata

from .chat_reminders import DAY, PERIOD, CLOCK, RELATIVE, WHEN, expand_day


_COMMIT = re.compile(
    rf"(?:我(?P<when>{DAY}(?:{PERIOD})?{CLOCK}|{RELATIVE.pattern})|"
    r"(?P<before>.+?)我)(?:还)?(?:得|必须|一定要)(?:记得)?(?P<task>.+)"
)
DEPARTURES = ("出发", "出门", "动身", "启程")
_PLAN = re.compile(
    rf"(?:我(?P<when>{DAY}(?:{PERIOD})?{CLOCK})|(?P<before>.+?)\s*,?\s*我)"
    r"(?:还)?(?P<intention>需要|要)?(?P<task>.+)"
)
_REMEMBER = re.compile(r"我(?:得|要|必须|一定要)记得(.+)")
_UNCERTAIN = re.compile(
    r"""[，,。!！?？“”‘’"'「」:：;；\n]|如果|可能|也许|还是|或者|好像|不用|不要|不必|不想|"""
    r"不一定|取消|怎么|如何|能否|是不是|要不要|举例|翻译|这句话|提醒|闹钟|起床|确认|"
    r"(?:吗|么|嘛|吧|呢|了|的话|没有|对不对)$"
)


def personal_plan(words):
    """A dated intention can suggest a reminder, but cannot authorize one."""
    if len(words) > 160 or "我" not in words:
        return
    words = "我" + expand_day(words[1:]) if words.startswith("我") else expand_day(words)
    match = _PLAN.fullmatch(words)
    if not match:
        return
    clock = WHEN.fullmatch(match["when"] or match["before"])
    task = match["task"].strip()
    if not match["intention"] and not task.startswith(DEPARTURES):
        return
    if (clock and clock["day"] and len(task) >= 2 and not _UNCERTAIN.search(task)
            and not re.search(r"^(?:你|不|是|么|知道|不要|看情况)|然后|还要|提前|之前|的话|待办|简报", task)
            and not WHEN.search(task) and not RELATIVE.search(task)):
        return task, clock


def personal_todo(text):
    """An exact time plus obligation, or an explicit intention to remember a task."""
    if len(text) > 160:
        return None
    words = unicodedata.normalize("NFKC", text).strip().rstrip("。!").strip()
    words = "我" + expand_day(words[1:]) if words.startswith("我") else expand_day(words)
    early = _REMEMBER.fullmatch(words)
    if early:
        task = early[1]
        when = ""
    elif match := _COMMIT.fullmatch(words):
        when = match["when"] or match["before"]
        if not (WHEN.fullmatch(when) or RELATIVE.fullmatch(when)):
            return None
        task = match["task"]
    else:
        return None
    if (len(task) < 2 or task.startswith(("到", "分", "知", "益", "意", "了", "不", "有", "看情况", "亏", "奖"))
            or _UNCERTAIN.search(task) or (when and (WHEN.search(task) or RELATIVE.search(task)))):
        return None
    return f"待办：{when}{task}"
