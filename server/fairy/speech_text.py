"""Prepare a spoken rendering of a written answer without changing the saved reply."""
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


_LINK = re.compile(r"!?\[([^\]\n]*)\]\((https?://(?:[^()\s]|\([^()\s]*\))+)\)", re.I)
_BARE_URL = re.compile(r"https?://[^\s<>\[\]（）。，、！？；“”]+", re.I)
_TEMPERATURE = re.compile(r"(?<![\d.])([+−-]?)(\d+(?:\.\d+)?)\s*(?:°\s*C|℃)(?![a-zA-Z])")
_CLOCK = re.compile(
    r"(?P<lead>(?:\d{4}-\d{2}-\d{2}|\d{1,2}月\d{1,2}日|早上|晚上|上午|下午|中午|凌晨|时间是)\s*)"
    r"(?P<h>[01]?\d|2[0-3]):(?P<m>[0-5]\d)(?![:\d])"
)
_ZONE = re.compile(r"[（(](UTC|[A-Za-z]+(?:/[A-Za-z0-9_+-]+)+)[）)]")
_ZONE_NAMES = {
    "Asia/Shanghai": "北京时间", "Asia/Hong_Kong": "香港时间", "Asia/Taipei": "台北时间",
    "Asia/Tokyo": "东京时间", "America/New_York": "纽约时间", "America/Los_Angeles": "洛杉矶时间",
    "Europe/London": "伦敦时间", "UTC": "协调世界时", "Etc/UTC": "协调世界时",
}

_SENTENCE_END = re.compile(r"(?<=[。！？!?；;])|(?<=\.)\s+|\n+")
_STRONG_BOUNDARY = re.compile(r"[。！？!?；;…]\s*|\.(?:\s+|$)|\n+")
_CLAUSE_BOUNDARY = re.compile(r"[，、：,]\s*|\s+")


def spoken_answer(text):
    def link(match):
        label, url = match.groups()
        host = url.partition("://")[2].partition("/")[0]
        if not label or label == url or label.casefold() == host.casefold():
            return "链接见文字回复"
        return label

    def clock(match):
        minutes = match["m"]
        lead = re.sub(r"(\d{4})-(\d{2})-(\d{2})", lambda d: f"{d[1]}年{int(d[2])}月{int(d[3])}日", match["lead"])
        return f"{lead}{int(match['h'])}点" + (minutes + "分" if minutes != "00" else "整")

    def timezone(match):
        zone = match[1]
        if zone in _ZONE_NAMES:
            return "（" + _ZONE_NAMES[zone] + "）"
        try:
            ZoneInfo(zone)
        except ZoneInfoNotFoundError:
            return match[0]
        if zone.startswith("Etc/GMT"):
            # IANA Etc/GMT signs run in the opposite direction to UTC offsets.
            offset = -int(zone.removeprefix("Etc/GMT") or "0")
            return f"（协调世界时{offset:+d}小时）"
        city = zone.rsplit("/", 1)[-1].replace("_", " ")
        return f"（{city} 时间）"

    text = re.sub(r"(?ms)^\s*```[^\n]*\n.*?^\s*```[ \t]*$", "代码见文字回复。", text)
    text = _LINK.sub(link, text)
    text = _BARE_URL.sub(lambda m: "链接见文字回复" + m[0][len(m[0].rstrip(".,;:!?")):], text)
    text = re.sub(r"(?m)^\s*(?:#{1,6}|>|[-*+])\s+", "", text)
    text = re.sub(r"(\*\*)(?=\S)([^\n]+?)(?<=\S)\1", r"\2", text)
    text = re.sub(r"(?<![a-zA-Z0-9_])(__|_|\*)(?=\S)([^\n]+?)(?<=\S)\1(?![a-zA-Z0-9_])", r"\2", text)
    text = re.sub(r"`([^`\n]+)`", r"\1", text)
    text = _TEMPERATURE.sub(lambda m: ("零下" if m[1] in ("-", "−") else "") + m[2] + "摄氏度", text)
    text = _CLOCK.sub(clock, text)
    text = _ZONE.sub(timezone, text)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return "\n".join(line + "。" if index + 1 < len(lines) and line[-1] not in "。！？!?；;，,：:.…" else line
                     for index, line in enumerate(lines))


def bounded_phrases(text, limit):
    """Use complete sentences, then clauses, within the synthesizer's character limit."""
    while len(text) > limit:
        head = text[:limit]
        boundaries = list(_STRONG_BOUNDARY.finditer(head)) or list(_CLAUSE_BOUNDARY.finditer(head))
        end = boundaries[-1].end() if boundaries else limit
        if part := text[:end].strip():
            yield part
        text = text[end:].lstrip()
    if text:
        yield text


def split_sentences(text, limit=120):
    merged = []
    for piece in _SENTENCE_END.split(text or ""):
        piece = piece.strip()
        if not piece:
            continue
        if merged and len(piece) < 8:
            separator = " " if merged[-1].isascii() and piece.isascii() else ""
            merged[-1] += separator + piece
        else:
            merged.append(piece)
    return [part for sentence in merged for part in bounded_phrases(sentence, limit)]
