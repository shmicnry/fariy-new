"""One bounded public reading in a free home slot. No owner text is sent to a publisher."""
import hashlib
import re
import unicodedata
from datetime import datetime, timedelta
from html.parser import HTMLParser
from urllib.parse import urlsplit

from . import briefings, growth, home, home_explore, home_spaces, home_study, outlook, world_news
from .store import Record, view


class _Paragraphs(HTMLParser):
    _SKIP = {"script", "style", "iframe", "noscript", "template", "footer", "nav", "aside", "form", "svg"}

    def __init__(self):
        super().__init__()
        self.depth = 0
        self.buffer = None
        self.lead = ""

    def handle_starttag(self, tag, attrs):
        if tag in self._SKIP:
            self.depth += 1
        elif tag == "p" and not self.depth:
            self.buffer = []

    def handle_data(self, data):
        if self.buffer is not None and not self.depth:
            self.buffer.append(data)

    def handle_endtag(self, tag):
        if tag in self._SKIP:
            self.depth = max(0, self.depth - 1)
        if self.depth or tag != "p" or self.buffer is None:
            return
        value = " ".join("".join(self.buffer).split())
        self.buffer = None
        compact = unicodedata.normalize("NFKC", value).replace(" ", "").casefold()
        if (not self.lead and len(re.findall("[一-鿿]", value)) >= 18 and not world_news._UNSAFE.search(compact)
                and not any(unicodedata.category(ch).startswith("C") for ch in value)):
            self.lead = value[:120]


def _excerpt(html):
    # Limit parsing to the publisher's body. CCTV stores a static HTML string
    # inside a script. Never evaluate the script or fall back to page chrome.
    if not html:
        return ""
    _, marker, body = html.partition("<!--正文start-->")
    if marker:
        body, end, _ = body.partition("<!--正文end-->")
        if not end:
            return ""
    else:
        literal = re.search(r"(?m)^[ \t]*var[ \t]+contentdate[ \t]*=[ \t]*'([^'\r\n]+)'[ \t]*;?[ \t]*\r?$", html)
        if not literal:
            return ""
        body = literal[1]
    parser = _Paragraphs()
    try:
        parser.feed(body)
        parser.close()
        return parser.lead
    except (ValueError, AssertionError):
        return ""


def _key(item):
    title = re.sub(r"\W", "", unicodedata.normalize("NFKC", item["title"]).casefold())
    return hashlib.sha256(title.encode()).hexdigest()[:24]


def _pick(rows, current, hosts, focus, seen, preferred=None):
    candidates = [a for a in rows if world_news.valid(a, current, hosts)]
    chosen, topics, publishers = [], set(), set()
    while candidates and len(chosen) < 6:
        section = "world" if len(chosen) % 2 else "domestic"
        item = min(candidates, key=lambda a: (
                   bool(preferred and not chosen and not briefings.relevant(a, preferred)),
                   a["section"] != section, _key(a) in seen,
                   a["topic"] in topics, a["topic"] != focus, a["source"] in publishers))
        chosen.append(item)
        topics.add(item["topic"])
        publishers.add(item["source"])
        candidates = [a for a in candidates if a["url"] != item["url"] and _key(a) != _key(item)]
    return chosen


def _grant(s, current, data):
    prefs, _ = home.preferences(s)
    if not outlook._news_allowed(s, prefs, data) or not outlook._idle(s, current, prefs):
        return
    hosts = outlook._hosts(s)
    if home_study.has_direction(s) or not world_news.available(hosts) or home._feedback(s).get("read", 0) < 0:
        return
    return (hosts, data["revision"], growth.settings(s), prefs.revision, home_spaces.policy(s, "life")["revision"])


def _edition(current, items):
    return dict(day=outlook._day(current).isoformat(), keys=[_key(a) for a in items],
                topics=sorted({a["topic"] for a in items}),
                hosts=sorted({"https://" + urlsplit(a["url"]).hostname for a in items}))


def read_due(db, current=None):
    clock = outlook._now if current is None else lambda: current
    start = clock()
    today = outlook._day(start)
    with db.tx() as s:
        row = outlook._row(s)
        data = outlook._data(row)
        if not data.get("news_enabled"):
            return
        if data.get("checked_at") and outlook._day(datetime.fromisoformat(data["checked_at"])) >= today:
            return
        grant = _grant(s, start, data)
        if (not grant or not home_explore._eligible(s, start, "read", None, None)
                or home._stale(s, db, start)):
            return
        active = outlook._active(s, home.preferences(s)[0], start)
        focus = active["focus"] if active else ""
        preferred = briefings.preferred_topic(s, data)
        cutoff = (today - timedelta(days=outlook._DAYS - 1)).isoformat()
        editions = [e for e in data.get("editions", []) if e["day"] >= cutoff]
        seen = {k for e in editions for k in e["keys"]}
        activity = db.add(s, "owner", "home_activity", dict(space="life", activity="read", action="news",
                          autonomous=True, reason="看看近期的国内和国际报道。"), "running")
        activity.created_at = data["checked_at"] = start.isoformat()
        rid = activity.id
        outlook._save(db, s, row, data, announce=False)

    def valid(s, job, snapshot, at):
        return (job and job.status == "running" and outlook._day(at) == today
                and snapshot.get("checked_at") == start.isoformat() and _grant(s, at, snapshot) == grant)

    def check():
        with db.sessions() as s:
            return valid(s, s.get(Record, rid), outlook._data(outlook._row(s)), clock())

    hosts = grant[0]
    items = _pick(world_news.collect(start, hosts, check), start, hosts, focus, seen, preferred)
    leads = {}
    for item in items[:2]:
        if not check():
            break
        lead = _excerpt(world_news.fetch(item["url"]))
        if lead:
            leads[item["url"]] = lead

    with db.tx() as s:
        row = outlook._row(s)
        latest = outlook._data(row)
        job = s.get(Record, rid)
        if not job or job.status != "running":
            return
        end = clock()
        status, summary = "cancelled", "阅读条件变化，已停止并丢弃本轮内容。"
        if valid(s, job, latest, end):
            items = [a for a in items if world_news.valid(a, end, hosts)]
            latest["last_error"] = not items
            if items:
                leads = {a["url"]: leads[a["url"]] for a in items if a["url"] in leads}
                latest.update(articles=items, leads=leads)
                fresh = [a for a in items if _key(a) not in seen]
                if fresh:
                    editions.append(_edition(end, fresh))
                latest["editions"] = editions
                status = "completed"
                summary = f"浏览了 {len(items)} 条新闻标题，其中 {len(leads)} 条读到正文片段。"
            else:
                status, summary = "failed", "这次没读到可用的近期报道。"
            outlook._save(db, s, row, latest)
        home._change(job, status, summary=summary, verification="news_index" if items and status == "completed"
                     else "unverified", finished_at=end.isoformat())
        db.emit(s, "owner", "home.activity_finished", {"id": rid, "status": status})
        return view(job)
