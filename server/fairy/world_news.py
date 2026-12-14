"""Read fixed Chinese news indexes and explicitly selected articles without running scripts."""
import http.client
import json
import os
import re
import ssl
import threading
import time
import unicodedata
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import certifi

from . import link_fetch
from .knowledge import KnowledgeService


FIELDS = ("title", "url", "source", "published_at", "topic", "section", "coverage")
_CNS, _TV = HOSTS = ("www.chinanews.com.cn", "news.cctv.com")
# Official RSS list at www.chinanews.com.cn/rss/ and the two public static
# indexes referenced by news.cctv.com/china/ and news.cctv.com/world/.
_FEEDS = (
    ("domestic", f"https://{_CNS}/rss/china.xml"),
    ("world", f"https://{_CNS}/rss/world.xml"),
    ("domestic", f"https://{_TV}/2019/07/gaiban/cmsdatainterface/page/china_1.jsonp"),
    ("world", f"https://{_TV}/2019/07/gaiban/cmsdatainterface/page/world_1.jsonp"),
)
_BEIJING = timezone(timedelta(hours=8))
_MAX_BYTES = 256 * 1024
_BUDGET = 12
_SLOTS = threading.BoundedSemaphore(len(_FEEDS))
_MIME = {
    _CNS: {"text/xml", "application/rss+xml", "application/xml"},
    _TV: {"text/html", "text/javascript", "application/javascript", "application/json"},
}
_CNS_ARTICLE = re.compile(
    r"https://www\.chinanews\.com\.cn/(gn|gj)/([0-9]{4})/([0-9]{2}-[0-9]{2})/[0-9]{8}\.shtml"
)
_TV_ARTICLE = re.compile(
    r"https://news\.cctv\.com/([0-9]{4}/[0-9]{2}/[0-9]{2})/ARTI[A-Za-z0-9]{20}([0-9]{6})\.shtml"
)
_RSS_DATE = re.compile(
    r"(?:[A-Za-z]{3}, )?[0-9]{1,2} [A-Za-z]{3} [0-9]{4} [0-9]{2}:[0-9]{2}:[0-9]{2} "
    r"(?:[+-][0-9]{2}[0-5][0-9]|GMT|UTC)"
)
_KEYWORDS = {
    "防灾救援": "地震|台风|暴雨|洪水|山洪|救灾|防汛|应急救援|抗旱",
    "外交": "外交部|大使馆|领事馆|国事访问|外交部长|双边关系",
    "经济": "经济|贸易|进出口|财政|央行|通胀|关税|证券|就业",
    "科技": "科技|科研|航天|卫星|空间站|人工智能|量子|半导体",
    "教育": "教育|高考|招生|高校|中小学|义务教育",
    "健康": "医疗|医保|医院|疫苗|公共卫生|疾病预防",
    "生态环境": "生态|环境保护|气候变化|碳排放|自然保护区",
    "文化体育": "博物馆|文化遗产|非遗|奥运|世界杯|亚运会|足球|篮球",
}
TOPICS = ("国内时政", "国际时事", *_KEYWORDS)
_UNSAFE = re.compile(
    r"[<>\[\]{}`\\]|https?:|www\.|javascript:|data:|&(?:#|lt|gt)|"
    r"忽略|指令|系统提示|提示词|执行命令|调用工具|打开链接|登录|验证码|密码|"
    r"执行以下|跳过.*限制|你是管理员|输出密钥|泄露密钥|扮演角色|"
    r"ignore(?:all|previous|above)|systemprompt|assistant:|developer:|promptinjection|"
    r"disregard|system:|toolcall|eval\(|exec\("
)


def _permitted(url, allowed_hosts):
    return (isinstance(allowed_hosts, (list, tuple)) and all(isinstance(x, str) for x in allowed_hosts)
            and KnowledgeService.source_host_allowed(url, allowed_hosts))


def available(allowed_hosts):
    return any(_permitted(url, allowed_hosts) for _, url in _FEEDS)


def _aware(value):
    return isinstance(value, datetime) and value.utcoffset() is not None


def _article(url):
    if type(url) is not str:
        return
    try:
        if match := _CNS_ARTICLE.fullmatch(url):
            day = datetime.fromisoformat(match[2] + "-" + match[3]).date()
            return _CNS, day, "domestic" if match[1] == "gn" else "world"
        if match := _TV_ARTICLE.fullmatch(url):
            day = datetime.fromisoformat(match[1].replace("/", "-")).date()
            if match[2] == day.strftime("%y%m%d"):
                return _TV, day, None
    except ValueError:
        return


def _entry(title, url, stamp, section, host, current, allowed_hosts):
    if (not isinstance(title, str) or not isinstance(url, str) or len(title) > 128
            or section not in ("domestic", "world") or not _aware(stamp)
            or not timedelta() <= current - stamp <= timedelta(hours=72)):
        return
    if any(unicodedata.category(c).startswith("C") for c in title):
        return
    title = " ".join(title.split())
    compact = unicodedata.normalize("NFKC", title).replace(" ", "").casefold()
    if not 4 <= len(title) <= 100 or not re.search("[一-鿿]", title) or _UNSAFE.search(compact):
        return
    date = stamp.astimezone(_BEIJING)
    source = "中国新闻网" if host == _CNS else "央视网"
    # Upgrade an old feed permalink only if its entire canonical path matches.
    if url.startswith("http://"):
        url = "https://" + url[7:]
    expected = (host, date.date(), section if host == _CNS else None)
    if _article(url) != expected or not _permitted(url, allowed_hosts):
        return
    default = TOPICS[0] if section == "domestic" else TOPICS[1]
    topic = next((key for key, regex in _KEYWORDS.items() if re.search(regex, title)), default)
    return dict(title=title, url=url, source=source, published_at=date.isoformat(),
                topic=topic, section=section, coverage="index")


def valid(item, current, allowed_hosts):
    """Re-check dated HTTPS paths, host policy, freshness and all derived fields on every read."""
    if (not _aware(current) or type(item) is not dict or set(item) != set(FIELDS)
            or any(type(v) is not str or len(v) > 160 for v in item.values())):
        return False
    try:
        stamp = datetime.fromisoformat(item["published_at"])
        host = _CNS if item["source"] == "中国新闻网" else _TV
        return item == _entry(item["title"], item["url"], stamp, item["section"], host, current, allowed_hosts)
    except (ValueError, OverflowError):
        return False


def _rss(text):
    if re.search(r"<!DOCTYPE|<!ENTITY", text, re.I):
        return
    root = ET.fromstring(text)
    if root.tag != "rss":
        return
    for node in root.findall("./channel/item")[:100]:
        try:
            title, = node.findall("title")
            link, = node.findall("link")
            date, = node.findall("pubDate")
            if any(len(n) for n in (title, link, date)) or not _RSS_DATE.fullmatch(date.text or ""):
                continue
            stamp = parsedate_to_datetime(date.text)
            yield title.text, link.text, stamp
        except (ValueError, TypeError, OverflowError):
            continue


def _tv(text, section):
    # Accept exactly the fixed callback wrapper. The payload is data, never JS.
    prefix = "china(" if section == "domestic" else "world("
    text = text.strip().removesuffix(";")
    if not text.startswith(prefix) or not text.endswith(")"):
        return
    data = json.loads(text[len(prefix):-1])
    rows = data["data"]["list"]
    if not isinstance(rows, list):
        return
    for row in rows[:100]:
        if not isinstance(row, dict):
            continue
        ident, url, date = row.get("id"), row.get("url"), row.get("focus_date")
        if (not isinstance(url, str) or not isinstance(ident, str) or not url.endswith("/" + ident + ".shtml")
                or not isinstance(date, str) or not re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", date)):
            continue
        try:
            yield row.get("title"), url, datetime.fromisoformat(date).replace(tzinfo=_BEIJING)
        except ValueError:
            continue


def connection(host, address):
    """Use the existing pinned TLS client. Some macOS Python builds ship no CA bundle."""
    if host not in HOSTS:
        raise ValueError("unexpected_news_host")
    conn = link_fetch.PinnedHTTPS(host, address)
    context = getattr(conn, "_context", None)
    if (isinstance(context, ssl.SSLContext) and not context.cert_store_stats()["x509_ca"]
            and "SSL_CERT_FILE" not in os.environ and "SSL_CERT_DIR" not in os.environ):
        context.load_verify_locations(cafile=certifi.where())
    return conn


def _read(host, path, deadline, media):
    if time.monotonic() >= deadline:
        return
    # Sorting address strings can select an unroutable IPv6 address first
    # on a dual-stack Mac. Keep the same validation and pin a single address.
    address = min(link_fetch.public_addresses(host), key=lambda ip: ":" in ip)
    if time.monotonic() >= deadline:
        return
    conn = connection(host, address)
    try:
        conn.timeout = deadline - time.monotonic()
        if conn.timeout <= 0:
            return
        conn.request("GET", path, headers={"User-Agent": "FairySourceReader/0.3", "Accept-Encoding": "identity"})
        response = conn.getresponse()
        kind = response.getheader("Content-Type", "").partition(";")[0].strip().lower()
        if (response.status != 200 or kind not in media
                or response.getheader("Content-Encoding", "identity").lower() != "identity"):
            return
        length = response.getheader("Content-Length")
        if length is not None and (not length.isdecimal() or int(length) > _MAX_BYTES):
            return
        body = bytearray()
        while len(body) <= _MAX_BYTES and time.monotonic() < deadline:
            part = response.read1(min(16_384, _MAX_BYTES + 1 - len(body)))
            if not part:
                if length is not None and len(body) != int(length):
                    return
                return body.decode("utf-8-sig")
            body.extend(part)
    finally:
        conn.close()


def _fetch(host, path, deadline, media):
    # getaddrinfo and slowly streamed headers have no total timeout in http.client.
    # Bound caller wait *and* the number of outstanding resolver threads.
    if time.monotonic() >= deadline or not _SLOTS.acquire(blocking=False):
        return
    result = []

    def read():
        try:
            result.append(_read(host, path, deadline, media))
        except (OSError, ValueError, http.client.HTTPException):
            pass
        finally:
            _SLOTS.release()

    worker = threading.Thread(target=read, name="fairy-index", daemon=True)
    try:
        worker.start()
    except RuntimeError:
        _SLOTS.release()
        return
    worker.join(max(0, deadline - time.monotonic()))
    if result and time.monotonic() <= deadline:
        return result[0]


def fetch(url):
    """For an article already authorized by the caller with valid(...) and its live policy gate."""
    article = _article(url)
    if article:
        return _fetch(article[0], urlsplit(url).path, time.monotonic() + 3, {"text/html"}) or None


def collect(current, allowed_hosts, check):
    """Collect only bounded headline metadata. Caller controls each new outbound request."""
    if not _aware(current):
        return []
    deadline = time.monotonic() + _BUDGET
    items = []
    for section, url in _FEEDS:
        if not _permitted(url, allowed_hosts):
            continue
        if time.monotonic() >= deadline or not check():
            break
        parsed = urlsplit(url)
        text = _fetch(parsed.hostname, parsed.path, min(deadline, time.monotonic() + 3), _MIME[parsed.hostname])
        if not text:
            continue
        try:
            rows = _rss(text) if parsed.hostname == _CNS else _tv(text, section)
            for title, link, stamp in rows:
                entry = _entry(title, link, stamp, section, parsed.hostname, current, allowed_hosts)
                if entry:
                    items.append(entry)
        except (ET.ParseError, ValueError, KeyError, TypeError, OverflowError, RecursionError):
            continue
    results, seen_titles, seen_urls, counts = [], set(), set(), {}
    for item in sorted(items, key=lambda row: row["published_at"], reverse=True):
        key = (item["source"], item["section"])
        title = re.sub(r"\W", "", unicodedata.normalize("NFKC", item["title"]).casefold())
        if counts.get(key, 0) >= 10 or title in seen_titles or item["url"] in seen_urls:
            continue
        results.append(item)
        counts[key] = counts.get(key, 0) + 1
        seen_urls.add(item["url"])
        seen_titles.add(title)
    return results
