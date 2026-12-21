"""Read-only official rail supplier. Untrusted labels never become actions."""
import re
from datetime import datetime
from zoneinfo import ZoneInfo
from urllib.parse import unquote, urlsplit

from . import browser_session, card_layout, decision, web_search, web_skills

START = "https://kyfw.12306.cn/otn/leftTicket/init"
NAME = r"[\u4e00-\u9fff]{1,12}"
TIME = r"(?:[01]\d|2[0-3]):[0-5]\d"


def stations(terms):
    if not re.search(r"高铁|动车|火车|铁路|列车", terms):
        return
    route = re.sub(r"(?:高铁|动车|火车|铁路|列车)\s*票?|车次|票价", " ", terms).strip()
    found = re.fullmatch(rf"从?({NAME}?)\s*(?:到|至|往|→|\s)\s*({NAME})", route)
    if found and found[1] != found[2]:
        return found.groups()


def _option(cells, cutoff):
    first, *seats = cells
    lines = first[0].strip().splitlines()
    code, *_, start, end, depart, arrive, duration, offset = lines
    if not (re.fullmatch(r"[A-Z]?[0-9]{1,5}", code)
            and all(re.fullmatch(NAME, name) for name in (start, end))
            and all(re.fullmatch(TIME, t) for t in (depart, arrive))
            and re.fullmatch(r"\d{2,3}:[0-5]\d", duration)
            and re.fullmatch(r"(?:当日|次日|第[一二三四五六七八九十]+日)到达", offset)):
        raise ValueError
    if depart <= cutoff:
        return code, [f"{code}  {depart}–{arrive}\n{start} → {end} · {duration}", "已到发车时间"], False
    entries = {}
    incomplete = False
    for value, label in seats:
        if not label:
            if value in ("有", "候补", "无") or value.isdigit():
                incomplete = True
            continue
        found = re.fullmatch(rf"{code}次列车，({NAME})票价(\d{{1,5}}(?:\.\d{{1,2}})?)元，余票(有|无|候补|\d{{1,4}})", label)
        if not found or found[3] != value or found[1] in entries:
            raise ValueError
        status = f"余{value}张" if value.isdigit() else {"有": "有票", "无": "无票"}.get(value, value)
        entries[found[1]] = f"{found[1]}  {found[2]}元 · {status}"
    if "二等座" in entries:
        entries = {"二等座": entries["二等座"], **entries}
    detail = list(entries.values())
    if incomplete or not detail:
        detail.append("部分席别价格未核实" if detail else "票价未核实")
    suffix = "" if offset == "当日到达" else " " + offset
    return code, [f"{code}  {depart}–{arrive}{suffix}\n{start} → {end} · {duration}", "\n".join(detail)], bool(entries)


def parse(data, names, day):
    try:
        start, end = names
        target = data["address"]
        pattern = (re.escape(START) + rf"\?linktypeid=dc&fs={start},[A-Z]{{3}}&ts={end},[A-Z]{{3}}"
                   + rf"&date={day.isoformat()}&flag=N,N,Y")
        if not re.fullmatch(pattern, unquote(target)) or re.search(r"[\s()\\#]", target):
            return
        summary = re.sub(r"\s+", "", data["summary"])
        count = re.fullmatch(rf"{start}-->{end}（0?{day.month}月0?{day.day}日周[一二三四五六日]）共计(\d+)个车次", summary)
        rows = data["rows"]
        if not count or not 0 < len(rows) == int(count[1]) <= 200:
            return
        now = datetime.now(ZoneInfo("Asia/Shanghai"))
        cutoff = now.strftime("%H:%M") if day == now.date() else ""
        options = [_option(cells, cutoff) for cells in rows]
        codes = {code for code, _, _ in options}
        if len(codes) != len(rows) or not any(priced for _, _, priced in options):
            return
    except (IndexError, KeyError, TypeError, ValueError, AttributeError):
        return
    title = f"{start} → {end}"
    kinds = "、".join(f"{k}字头 {sum(c.startswith(k) for c in codes)}" for k in ("G", "D") if any(c.startswith(k) for c in codes))
    header = f"{day.isoformat()} · 直达共 {len(rows)} 趟" + (" · " + kinds if kinds else "")
    footer = f"铁路 12306 · 北京时间 {now:%m/%d %H:%M} 查询，票价及余票会变化"
    items = [row for _, row, _ in options]
    card = card_layout.catalog(title, header, items, footer)
    if card:
        reply = "\n".join([header, title, *["\n".join(row) for row in items], footer])
        return reply + f"\n\n来源：[kyfw.12306.cn]({target})", card


async def lookup(visit, terms, day):
    names = stations(terms)
    endpoint = web_search.search_url()
    if not names or not endpoint or day < datetime.now(ZoneInfo("Asia/Shanghai")).date():
        return
    grant = browser_session.authorization(visit.service)
    if grant is None:
        return
    with visit.service.db.sessions() as session:
        epoch = visit.current(session)
        ranks = web_skills.skills(session,epoch,urlsplit(START).netloc) if epoch is not None else {}
    if epoch is None:
        return

    def valid():
        with visit.service.db.sessions() as session:
            current = visit.current(session)
        return current == epoch and web_search.search_url() == endpoint and browser_session.authorization(visit.service) == grant

    data, window = await browser_session.open_page(grant, valid, url=START, corrected=None,
                                                   hints=web_skills.hints(ranks),
                                                   timetable=dict(stations=names, day=day.isoformat()))
    if window:
        window.close()
    if not data or not valid() or not (verified := parse(data, names, day)):
        return
    reply, visit.presentation = verified
    web_skills.remember(visit, epoch, data, ranks, True)
    visit.rendered = visit.attempted = visit.observed = visit.visible = True
    return reply, dict(provider="searxng", result_count=len(data["rows"]), browser_used=True, cloud_used=False,
                       public_terms=terms, query_day=day.isoformat(), price_query=True,
                       decision=decision.receipt("search", "verified", ["check", "search", "read", "desktop", "observe", "verify"],
                                                 learned=visit.learned))
