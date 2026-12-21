"""Derive presentation from the final reply without changing the chat transcript."""
import re
from itertools import groupby

from pydantic import BaseModel, ConfigDict, Field

from . import market_history, world_news


def _string(value, limit):
    return type(value) is str and len(value) <= limit and bool(value.strip())


def _array(value, low, high):
    return type(value) is list and low <= len(value) <= high


def _valid(block, detail_limit=300):
    if type(block) is not dict or ("title" in block and not _string(block["title"], 100)):
        return False
    kind = block.get("kind")
    fields = block.keys() - {"kind", "title"}
    if kind in ("text", "heading", "quote", "details"):
        return fields == {"text"} and _string(block["text"], 2000)
    if kind in ("list", "timeline"):
        items = block.get("items")
        return fields == {"items"} and _array(items, 1, 20) and all(_string(item, 500) for item in items)
    if kind in ("table", "metrics"):
        rows = block.get("rows")
        if (fields != {"rows"} or not _array(rows, 1 if kind == "metrics" else 2, 20)
                or not _array(rows[0], 2, 5)):
            return False
        columns = 2 if kind == "metrics" else len(rows[0])
        return all(_array(row, columns, columns) and all(
            _string(cell, detail_limit if i and j == 1 and kind == "table" and columns == 2 else 300)
            for j, cell in enumerate(row)) for i, row in enumerate(rows))
    values = block.get("values")
    if kind == "progress":
        return (fields == {"values"} and _array(values, 1, 1)
                and type(values[0]) in (int, float) and 0 <= values[0] <= 100)
    if kind == "trend":
        return (fields <= {"values", "text"} and ("text" not in block or _string(block["text"], 2000))
                and _array(values, 2, 60) and all(type(v) in (int, float) and abs(v) <= 1e12 for v in values))
    if kind == "article":
        return ("title" in block and fields == {"text", "url"} and _string(block["text"], 2000)
                and world_news._article(block["url"]) is not None)
    return False


def checked(family, title, blocks, *, detail_limit=300):
    """Validate the whole layout. Callers control the family and authority to use articles."""
    if (_string(title, 100) and _array(blocks, 1, 529 if family == "catalog" else 16) and all(_valid(block, detail_limit) for block in blocks)
            and any(block["kind"] != "heading" for block in blocks)):
        return dict(family=family, title=title, blocks=blocks)


def _brief(reply):
    heading, *stories = reply.split("\n\n")
    title, _, warning = heading.partition(" · ")
    if not stories or not title.endswith("简报") or not warning.startswith(f"{len(stories)} 条报道标题"):
        return
    blocks = [dict(kind="text", text=warning)]
    for story in stories:
        lines = story.splitlines()
        if len(lines) != 3:
            return
        blocks.append(dict(kind="article", title=lines[0], text=lines[1], url=lines[2]))
    return checked("briefing", title, blocks)


def _history(words, reply):
    match = re.fullmatch(r"(.+ · (\d+) 条日线)\n首末收盘涨跌幅 (\S+)，按收盘价计算的最大回撤 (\S+)。\n"
                         r"区间成交量合计 (\S+)（原单位）。(.+)", reply)
    if not match or market_history.answer(words) != reply:
        return
    title, count, change, drawdown, volume, note = match.groups()
    # Only verified OHLCV input reaches here. Keep the plotted series contiguous.
    samples = words.strip().replace("，", ",").splitlines()[-min(60, int(count)):]
    closes = [float(line.split(",")[4]) for line in samples]
    return checked("market", title, [
        dict(kind="metrics", rows=[["首末收盘涨跌幅", change], ["按收盘价计算的最大回撤", drawdown],
                                   ["区间成交量合计（原单位）", volume]]),
        dict(kind="trend", title="收盘价" if int(count) <= 60 else "收盘价（最后 60 条）", values=closes),
        dict(kind="text", text=note),
    ])


def _research(reply):
    title, *questions = re.split(r"\n\n(?=[1-4]\. )", reply)
    blocks = []
    for question in questions:
        label, *lines = question.splitlines()
        blocks.append(dict(kind="heading", text=label))
        for citation, group in groupby(lines, lambda line: bool(re.match(r"\[\d+\] 《", line))):
            if citation:
                blocks.append(dict(kind="list", items=list(group)))
            elif text := "\n".join(group).strip():
                blocks.append(dict(kind="text", text=text))
    return checked("research", title, blocks)


def _weather(reply):
    body, _, source = reply.partition("\n\n")
    from .weatherkit import MARK
    if source != MARK and not source.startswith("[预报来源：Open-Meteo]"):
        return
    title, *days = body.splitlines()
    if match := re.fullmatch(r"(.+)预计(.+)，最低 (\S+°C)，最高 (\S+°C)。", title):
        title, condition, low, high = match.groups()
        blocks = [dict(kind="metrics", rows=[["预计", condition], ["最低", low], ["最高", high]])]
        if days:
            blocks.append(dict(kind="text", text="\n".join(days)))
    elif days:
        blocks = [dict(kind="timeline", items=days)]
    else:
        return
    blocks.append(dict(kind="text", text=MARK if source == MARK else "预报来源：Open-Meteo"))
    return checked("weather", title.rstrip("："), blocks)


_BULLET = re.compile(r"^(?:[-*+•]\s+|\d+(?:\.(?!\d)|[、)])\s*)")
_TIME = re.compile(r"^(?:[0-2]?\d[:：][0-5]\d|\d{1,2}点|\d{4}-\d\d-\d\d|\d{1,2}月\d{1,2}日)")
_PROGRESS = re.compile(r"(.{0,30}(?:进度|完成率))[:： ]+(\d{1,3}(?:\.\d+)?)%")
_NUMBER = r"[+-]?\d{1,13}(?:\.\d{1,8})?"
_TREND = re.compile(r"(.{0,30}(?:趋势|曲线))[:：]\s*" + rf"({_NUMBER}(?:\s*[,，、→]\s*{_NUMBER})+)")


def _kind(line):
    if not line:
        return
    if re.match(r"^#{1,6} ", line):
        return "heading"
    if line.startswith(">"):
        return "quote"
    if "|" in line:
        return "table"
    if _TIME.match(_BULLET.sub("", line)):
        return "timeline"
    if _BULLET.match(line):
        return "list"
    if _PROGRESS.fullmatch(line):
        return "progress"
    if _TREND.fullmatch(line):
        return "trend"
    if re.fullmatch(r"[^：:]{1,30}[:：]\s*\S.{0,299}", line):
        return "metrics"
    return "text"


def numbered_list(lines, family="general", layout=None):
    """Recover line breaks lost between a title and consecutive numbered items."""
    if len(lines) not in (1, 2):
        return
    line = lines[-1]
    markers = list(re.finditer(r"(?<![^\s：:])([0-9]+)(?:\.(?!\d)|[、)])", line))
    if not 2 <= len(markers) <= 20 or any(m[1] != str(n) for n, m in enumerate(markers, 1)):
        return
    if len(lines) == 2 and (markers[0].start() or _BULLET.match(lines[0])):
        return
    heading = lines[0] if len(lines) == 2 else line[:markers[0].start()]
    title = heading.strip().lstrip("# ").rstrip("：:")
    if title.startswith("**") and title.endswith("**"):
        title = title[2:-2].strip()
    if layout is not None and (not title or layout != f"list:{len(markers)}"):
        return
    starts = [m.start() for m in markers] + [len(line)]
    items = [_BULLET.sub("", line[a:b].strip()) for a, b in zip(starts, starts[1:])]
    return checked(family, title or "Fairy", [dict(kind="list", items=items)])


def comparison(title, groups, *, context="", notes=()):
    """One heading per object, one row per attribute. No inferred values or actions."""
    blocks = [dict(kind="text", text=context)] if context else []
    seen = set()
    for label, pairs in groups:
        if not label or not pairs or label in seen or len({p[0] for p in pairs}) != len(pairs):
            return
        seen.add(label)
        blocks.append(dict(kind="table", title=label, rows=[["项目", "值"], *pairs]))
    if seen:
        blocks.extend(dict(kind="text", text=note) for note in notes)
        return checked("comparison", title, blocks)


class Attribute(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    label: str = Field(min_length=1, max_length=24)
    value: str = Field(min_length=1, max_length=120)


class Group(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=80)
    fields: list[Attribute] = Field(min_length=1, max_length=8)


class Grouping(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(max_length=80)
    groups: list[Group] = Field(max_length=8)


def bind_groups(reply, hint):
    """Allow only lossless, ordered partitions of the original reply, never generated links."""
    if len(hint.groups) < 2 or re.search(r"://|javascript:|[\x60<>]", reply, re.I):
        return
    rest = reply
    def take(value):
        nonlocal rest
        rest = rest.lstrip(" \t\n\r#*：:，,。；;、")
        if value and rest.startswith(value):
            rest = rest[len(value):]
            return True
        return False

    title = hint.title
    # Some replies put an overall heading and a second heading before inline groups.
    # Preserve that whole prefix, including any qualifiers the model omitted.
    prefix, marker, _ = reply.partition(hint.groups[0].name)
    if marker and prefix.rstrip().endswith("#") and title in prefix:
        title = prefix.rstrip(" #\t\r\n")
    if title and not take(title):
        return
    groups = []
    for group in hint.groups:
        if not take(group.name):
            return
        rows = []
        for item in group.fields:
            # A value may lack a printed label. Use a neutral label in that case.
            printed = take(item.label)
            if not take(item.value):
                return
            rows.append([item.label if printed else f"属性 {len(rows)+1}", item.value])
        groups.append((group.name, rows))
    if not rest.strip(" \t\n\r。；;"):
        return comparison(title or "对照", groups)


def sections(reply):
    """Accept complete groups only. Partial extraction must fall back to the original."""
    if "\n#" not in reply or len(reply) > 12000 or re.search(r"https?://|javascript:|~~~|\x60{3}", reply, re.I):
        return
    lines = [line.strip() for line in reply.splitlines() if line.strip()]
    groups = []
    for line in lines[1:]:
        if heading := re.fullmatch(r"#{1,6}\s+(.+)", line):
            groups.append((heading[1], []))
        elif groups and (field := re.fullmatch(r"([^\d:：][^:：]{0,49})[：:]\s*(.+)", line)):
            groups[-1][1].append([field[1].strip(), field[2].strip()])
        else:
            return
    if len(groups) > 1:
        return comparison(lines[0].lstrip("# "), groups)


def _generic(reply, force):
    if re.search(r"https?://|javascript:|~~~|```", reply, re.I):
        return
    lines = [line.strip() for line in reply.splitlines()]
    if force and (card := numbered_list([line for line in lines if line])):
        return card
    title = None
    if len(lines) > 1 and len(lines[0]) <= 100:
        first = _kind(lines[0])
        structured = next((_kind(line) for line in lines[1:] if line), "text") != "text"
        if first == "heading" or (first == "text" and (force or structured or lines[0].endswith(("：", ":")))):
            title = lines.pop(0).lstrip("# ").rstrip("：:")
            if title.startswith("**") and title.endswith("**"):
                title = title[2:-2].strip()
    blocks = []
    for kind, group in groupby(lines, _kind):
        if not kind:
            continue
        part = list(group)
        if kind == "heading":
            blocks.extend(dict(kind=kind, text=line.lstrip("# ")) for line in part)
        elif kind == "quote":
            blocks.append(dict(kind=kind, text="\n".join(line[1:].strip() for line in part)))
        elif kind in ("list", "timeline"):
            blocks.append(dict(kind=kind, items=[_BULLET.sub("", line) for line in part]))
        elif kind in ("progress", "trend"):
            for line in part:
                label, series = (_PROGRESS if kind == "progress" else _TREND).fullmatch(line).groups()
                values = [float(value) for value in re.split(r"[,，、→]", series)]
                block = dict(kind=kind, title=label, values=values)
                if kind == "trend":
                    block["text"] = series
                blocks.append(block)
        elif kind == "table":
            rows = [[cell.strip() for cell in line.strip("|").split("|")] for line in part]
            if (len(rows) < 3 or len(rows[1]) != len(rows[0])
                    or not all(re.fullmatch(r":?-{3,}:?", cell) for cell in rows[1])):
                return
            blocks.append(dict(kind=kind, rows=rows[:1] + rows[2:]))
        elif kind == "metrics" and (force or len(part) > 1):
            rows = [[s.strip() for s in re.split(r"[:：]", line, 1)] for line in part]
            blocks.append(dict(kind=kind, rows=rows))
        elif force and len(part) > 1 and all(len(line) <= 100 for line in part):
            blocks.append(dict(kind="list", items=part))
        else:
            blocks.append(dict(kind="text", text="\n".join(part)))
    if len(blocks) == 1 and blocks[0]["kind"] in ("list", "timeline") and len(blocks[0]["items"]) == 1:
        if not _valid(blocks[0]) or (not force and not title):
            return
        blocks = [dict(kind="text", text=blocks[0]["items"][0])]
    if force or title or any(b["kind"] != "text" for b in blocks):
        return checked("general", title or "Fairy", blocks)


def build(words: str, reply: str, route: dict, *, force: bool = False) -> dict | None:
    reply = reply.strip()
    if not reply:
        return
    provider = route.get("provider")
    if provider == "initiative":
        return _brief(reply) if route.get("trigger") == "news_brief" else None
    if provider == "home":
        if route.get("brief_request"):
            return _brief(reply)
        if re.match(r"【(生活|工作|研究)空间】分题调研\n", reply):
            return _research(reply)
        if reply.startswith("Fairy 后端硬件估算"):
            note, *models = reply.splitlines()
            rows = [line.split(" · ") for line in models]
            if rows and all(len(row) == 4 for row in rows):
                return checked("models", "本地模型选型", [
                    dict(kind="text", text=note),
                    dict(kind="table", rows=[["模型", "量化", "所需内存", "预估速度"], *rows]),
                ])
        if words.strip().lower().startswith(("分析k线", "分析日线")):
            return _history(words, reply)
    if provider in ("open-meteo", "weatherkit"):
        return _weather(reply)
    return sections(reply) or _generic(reply, force)


def catalog_detail_limit(count):
    # Retain the original short-cell allowance even for very large catalogs.
    return max(300, min(2000, 400_000 // max(1, count)))


def catalog(title, header, items, footer):
    """Keep every item in the payload. Clients may fold the preview only."""
    blocks = [dict(kind="text", text=header)]
    for index in range(0, len(items), 19):
        blocks.append(dict(kind="table", rows=[["选项", "详情"], *items[index:index + 19]]))
    blocks.append(dict(kind="text", text=footer))
    return checked("catalog", title, blocks, detail_limit=catalog_detail_limit(len(items))) if items else None
