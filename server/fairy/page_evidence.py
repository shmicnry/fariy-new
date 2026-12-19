"""Only public, currently selected facts can become offers. DOM text is never a command."""
from datetime import date
import re
import unicodedata
from urllib.parse import parse_qsl, unquote, urlsplit

from . import decision

ISO = re.compile(r"(?<!\d)\d{4}-\d\d-\d\d(?!\d)")
FULL = re.compile(r"(?<!\d)(\d{4})[年./-](\d{1,2})[月./-](\d{1,2})日?(?!\d)")
SHORT = re.compile(r"(?<!\d)(\d{1,2})[-月/](\d{1,2})(?!\d)")
MONEY = re.compile(r"(?:¥\s*(\d{1,7}(?:\.\d{1,2})?)(?![\d,.])|(?<![\d.,])(\d{1,7}(?:\.\d{1,2})?)\s*元)(?:\s*(起))?")
IGNORE = re.compile(r"参考|往年|历史|往返|售罄|售完|已过期|广告|推荐|日历|平均|最低|最高|暂无|登录|[~～]|(?:优惠|减|返|抵|券)\s*¥")
TIME = re.compile(r"(?<!\d)(?:[01]\d|2[0-3]):[0-5]\d(?!\d)")


def destination(url, day):
    """Only replace one whole date parameter, preserving every other byte. None means unsafe."""
    fields = parse_qsl(urlsplit(url).query, keep_blank_values=True)
    if any(re.search(r"token|secret|password|auth|signature|session|api.?key", k, re.I) for k, _ in fields):
        return None
    if not day:
        return url
    marks = ISO.findall(url)
    if marks != ISO.findall(unquote(url)) or len(marks) > 1:
        return None
    if not marks:
        return url
    old, = marks
    if old == day.isoformat() and not any(v == old for k, v in fields):
        return url
    if not any(v == old and sum(k == name for name, _ in fields) == 1 for k, v in fields):
        return None
    return url.replace(old, day.isoformat())


def ordered(text, terms):
    pos = 0
    for term in terms:
        i = text.find(term, pos)
        if i < 0:
            return False
        pos = i + len(term)
    return bool(terms)


def dated(text, day):
    return all(tuple(map(int, match)) == (day.month, day.day) for match in SHORT.findall(text)) and all(
        tuple(map(int, match)) == (day.year, day.month, day.day) for match in FULL.findall(text))


def selected_scope(frame, terms, day):
    """Return None for conflicts, False for incomplete filters, True for a bound search."""
    if frame.get("busy") or frame.get("blocked"):
        return None
    fields = " ".join(frame["fields"])
    title = frame["title"]
    words = terms.split()
    if (len(words) >= 3 and all(word in title for word in words[:2])
            and not ordered(title, words[:2])):
        return None
    selected = {}
    for i, values in enumerate(FULL.findall(fields)):
        try:
            selected[str(i)] = date(*map(int, values)).toordinal()
        except ValueError:
            return None
    if day and selected and decision.conflict(dict(selected, target=day.toordinal())):
        return None
    # Category can be in the page title. Direction must be present in live controls.
    bound = ordered(fields, words) or (len(words) >= 3 and words[-1] in title and ordered(fields, words[:-1]))
    if day:
        bound = bound and bool(selected)
    if day and (not dated(title, day) or not dated(fields, day)):
        return None
    return bound


VALUE = re.compile(r"([^\s\d¥￥，,、。;；:：~～–—]{1,16})\s*(?:¥\s*(\d{1,7}(?:\.\d{1,2})?)|(\d{1,7}(?:\.\d{1,2})?)\s*元)\s*(起?)")


def variants(text):
    """Multiple amounts are usable only with distinct, explicit labels in one group."""
    parts = re.split(r"[\n、，,;；]+", text.strip())
    pairs = []
    for part in parts:
        match = VALUE.fullmatch(part.strip())
        if not match or IGNORE.search(part) or any(p[0] == match[1] for p in pairs):
            return []
        number = match[2] or match[3]
        if float(number) <= 0:
            return []
        pairs.append([match[1], number + "元" + match[4]])
    return pairs if 2 <= len(pairs) <= 12 else []


def extract(frame, terms, day, *, now=None):
    """Bind a result either to its own full conditions or to a corroborated filter group."""
    if not frame.get("stable") or frame.get("busy") or frame.get("blocked"):
        return []
    bound = selected_scope(frame, terms, day)
    if bound is None:
        return []
    words = terms.split()
    offers = []
    for raw in frame["rows"]:
        row = unicodedata.normalize("NFKC", raw)
        if day and not dated(row, day):
            continue
        if not bound and not (ordered(row, words) and (not day or FULL.search(row))):
            continue
        row = "\n".join(s for s in row.splitlines() if not re.search(r"优惠券|满减券|折扣券", s))
        present = [word for word in words if word in row]
        if len(present) >= 2 and not ordered(row, present):
            continue
        if re.search(r"(?:¥\s*\d+(?:\.\d+)?|\d+元)\s*[-–—至]\s*\d", row):
            continue
        if re.search(r"\d{1,2}:\d\d\s*[-~至]\s*\d{1,2}:\d\d", row):
            continue
        prices = MONEY.findall(row)
        times = TIME.findall(row)
        if now and day and times and (day < now.date() or day == now.date() and times[0] <= now.strftime("%H:%M")):
            continue
        if len(prices) > 1 and 1 <= len(times) <= 2 and not IGNORE.search(row):
            start = TIME.search(row)
            prefix = row[:start.start()].strip()
            if prefix and not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]{1,15}", prefix):
                continue
            end = row.rindex(times[-1])
            if len(times) == 2 and row[start.end():end].strip(" –—\t\n"):
                continue
            tail = row[end+5:].strip()
            pairs = variants(tail)
            if len(pairs) == len(prices) and not re.search(r"\d\s*[:：]\s*\d", tail):
                label = " ".join(filter(None, [prefix, "–".join(times)]))
                pair = (label, "、".join(f"{k} {v}" for k, v in pairs))
                if pair not in offers:
                    offers.append(pair)
            continue
        if (len(prices) != 1 or IGNORE.search(row) or len(times) > 2
                or (not times and not ordered(row, words))):
            continue
        amount, yuan, lower = prices[0]
        if float(amount or yuan) <= 0:
            continue
        codes = re.findall(r"(?<![A-Za-z0-9])[A-Z]{1,4}\d{2,5}(?![A-Za-z0-9])", row)
        label = "–".join(times)
        if len(codes) == 1 and label:
            label = codes[0] + " " + label
        value = f"{amount or yuan}元{lower}"
        pair = (label, value)
        if pair not in offers:
            offers.append(pair)
    return [" ".join(filter(None, pair)) for pair in offers[:12]]
