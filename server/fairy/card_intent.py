"""Extract clear first-person commitments without giving the model write access."""

import re
import unicodedata

from .chat_reminders import DAY, PERIOD, CLOCK, RELATIVE, WHEN, expand_day


_COMMIT = re.compile(
    rf"(?:我(?P<when>{DAY}(?:{PERIOD})?{CLOCK}|{RELATIVE.pattern})|"
    r"(?P<before>.+?)我)(?:还)?(?:得|必须|一定要)(?:记得)?(?P<task>.+)"
)
_REMEMBER = re.compile(r"我(?:得|要|必须|一定要)记得(.+)")
_UNCERTAIN = re.compile(
    r"""[，,。!！?？“”‘’"'「」:：;；\n]|如果|可能|也许|还是|或者|好像|不用|不要|不必|不想|"""
    r"不一定|取消|怎么|如何|能否|是不是|要不要|举例|翻译|这句话|提醒|闹钟|起床|确认|"
    r"(?:吗|么|嘛|吧|呢|了|的话|没有|对不对)$"
)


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
