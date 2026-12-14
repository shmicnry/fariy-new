"""Parse owner task lists locally. Never pass an ambiguous fragment to single-card creation."""
import re
import unicodedata
from datetime import datetime

from .chat_reminders import (
    NO_TODO_ALERT, NUM, PART, RELATIVE, TODO_PREFIX, TODO_SUFFIX, WHEN,
    expand_day, local_zone, number, resolve_time, todo_parts,
)

_COUNTED = re.compile(
    rf"(?:请|麻烦)?(?:你)?(?:帮我|给我)?(?:添加|加|记下|记|创建|新建|新增|设置)"
    rf"(?P<count>{NUM}|几|多)[个条项件张]待办(?:事项|卡片)?[,:\s]*"
)
_UNSAFE = re.compile(r"""不要|别再|不想|取消|不用|不必|不需要|如果|或者|可能|怎么|如何|翻译|这句话|闹钟|叫醒|[?“”「」"《》]|[吗么呢]$""")
_LIMIT = 10


def _body(phrase):
    match = _COUNTED.match(phrase)
    if match and match["count"] != "一" and match["count"] != "1":
        return phrase[match.end():], None if match["count"] in ("几", "多") else number(match["count"]), True
    prefix = TODO_PREFIX.match(phrase)
    if prefix:
        return phrase[prefix.end():], None, False
    suffix = TODO_SUFFIX.fullmatch(phrase)
    if suffix:
        return suffix[1], None, False
    return "", None, False


def _split(body, counted):
    # Keep the comma in a single "买菜，明早九点" or "明早九点，买菜".
    parts = [p.strip() for p in re.split(r"[,、;\n]", body)]
    common = None
    if len(parts) >= 2:
        tail = expand_day(parts[-1].removesuffix("提醒我").strip())
        if tail and (WHEN.fullmatch(tail) or RELATIVE.fullmatch(tail) or PART.fullmatch(tail)):
            common = tail
            parts.pop()
        first = expand_day(parts[0].removesuffix("提醒我").strip())
        if len(parts) > 1 and (WHEN.fullmatch(first) or RELATIVE.fullmatch(first)):
            parts[0:2] = [first + parts[1]]
    # A plain comma in prose can separate clauses of a single task. Require
    # a list marker, explicit cardinality, or distinct schedule expressions.
    if not counted and not re.search(r"[、;\n]", body) and not any(
            WHEN.match(expand_day(p)) or RELATIVE.match(p) for p in parts[1:]):
        return [], None
    return parts, common


def answer_if_requested(service, turn, text, timezone_name):
    if "待办" not in text:
        return None
    words = unicodedata.normalize("NFKC", text).strip().rstrip("。!").strip()
    body, count, counted = _body(words)
    if not body and not counted:
        return None
    if not counted and not re.search(r"[、;\n]", body) and NO_TODO_ALERT.search(body):
        return None  # Single task with an explicit opt-out, in either order.
    parts, common = _split(body, counted)
    if not counted and len(parts) < 2:
        return None

    def ask(reason):
        return service.finish_turn(turn["id"], text=f"{reason} 这批待办还没保存，请把清单一起再发一次。",
                                   metadata={"provider": "cards", "cloud_used": False})

    if not 2 <= len(parts) <= _LIMIT or (count is not None and count != len(parts)):
        return ask("请用顿号分开每一项，数量要和清单一致，一次可以记 2 到 10 项。")
    if _UNSAFE.search(body) or NO_TODO_ALERT.search(body):
        return ask("我不确定哪些事需要记下，哪些需要提醒。")
    zone = local_zone(timezone_name)
    if zone is None:
        return ask("请检查设备时区。")
    now = datetime.fromisoformat(turn["created_at"]).astimezone(zone)
    tasks = []
    lines = []
    due = None
    for index, part in enumerate(parts, 1):
        parsed = todo_parts("待办:" + part)
        if not parsed:
            return ask(f"第 {index} 项要做什么？")
        title, when = parsed
        title = title.strip()
        if (not 1 <= len(title) <= 160 or title.startswith(("别", "不", "还是", "或", "再说"))
                or re.search(r"提醒我|待办|叫我起床|[。!]", title) or WHEN.search(title) or RELATIVE.search(title)):
            return ask(f"请把第 {index} 项的内容和时间说清楚。")
        if common and when:
            return ask("清单里有多处时间，请把时间放在对应事项前面。")
        expression = when or common
        if expression:
            clock = WHEN.fullmatch(expression)
            if due and clock and not clock["day"]:
                expression = due.date().isoformat() + " " + expression
            due, error = resolve_time(expression, now)
            if error:
                return ask(f"第 {index} 项，{error}")
        entry = (title, due.isoformat() if due else None)
        if entry in tasks:
            return ask(f"「{title}」出现了两次，请确认是否重复。")
        tasks.append(entry)
        lines.append(f"{index}. " + (due.strftime("%m月%d日 %H:%M") if due else "未定时间") + "　" + title)
    reply = f"记好了 {len(tasks)} 件待办。" + ("同一时间的事我会合在一起提醒你。" if due else "还没定提醒时间。")
    return service.finish_turn(turn["id"], text=reply + "\n" + "\n".join(lines), todo_batch=tasks,
                               metadata={"provider": "cards", "cloud_used": False})
