"""Compose public read methods from observation. No URLs, values, selectors or code in skills."""
import re
from datetime import date
from urllib.parse import parse_qsl, unquote, urlsplit

from . import card_layout, decision, growth, method_memory, page_evidence
from .link_fetch import validate_url

FAMILY = "web_list"
ACTIONS = dict(entry="查找入口",query="关键词", origin="起点", destination="终点", day="日期", search="查询",
               table="表格", article="独立条目", list="列表", group="重复分组", next="翻页", scroll="滚动")
PLAN = re.compile(r"(?:entry-)?(?:(?:query|origin-destination)(?:-day)?-search-)?(?:table|article|list|group)(?:-(?:next|scroll)){0,2}")
UNSAFE = re.compile(r"[\s\\<>#()@\[\]]|[^\x20-\x7e]|(?:login|session|token|passwd|secret|password|credential|api.?key|"
                    r"checkout|cart|logout|payment|purchase|createorder|subscribe|delete|redirect|sign(?:ature|in)|callback|oauth)", re.I)
PRICE = re.compile(r"[¥￥£$€]\s*\d|\d\s*(?:元|USD|EUR|CNY)",re.I)


def describe(key):
    if isinstance(key,str) and PLAN.fullmatch(key):
        return "网页技能", " → ".join(ACTIONS[k] for k in key.split("-")), "1"


def skills(session, epoch, host):
    if growth.settings(session)[0] == "off":
        return {}
    ranked = []
    for _,data,rank,wins,losses,_ in method_memory.history(session,epoch,FAMILY):
        if not describe(data["method"]) or data.get("version")!="1" or rank.paused:
            continue
        ranked.append((data["method"],rank,losses,wins,host in data["origins"]))
    return {k:(v,seen) for k,v,_,_,seen in sorted(ranked,key=lambda item:(not item[4],bool(item[2]),-item[1].score,-item[3]))}


def hints(ranks):
    return [key.split("-") for key in list(ranks)[:8]]


def goal(terms, day, ranks, price=True):
    words = terms.split()
    task = dict(query=terms, day=day.isoformat() if day else None, price=price)
    if len(words) >= 3 and day:
        task.update(origin=words[0], destination=words[1])
    task["hints"] = hints(ranks)
    return task


def destination(value, origin):
    if (not isinstance(value,str) or not value or len(value)>1000 or UNSAFE.search(value)
            or re.search(r"%(?![a-fA-F\d]{2})",value)):
        return ""
    try:
        url = validate_url(value)
        decoded = unquote(value,errors='strict')
        if (not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}",url.netloc) or url.netloc != origin or
                not value.startswith("https://"+origin+"/") or url.path.startswith("//")
                or UNSAFE.search(decoded.encode("ascii","ignore").decode())
                or re.search(r"[\x00-\x1f\x7f]",decoded)
                or re.search(r"%[a-f0-9]{2}|://.+://",decoded,re.I)):
            return ""
    except ValueError:
        return ""
    return value


def result_address(value, entry, task, used):
    """Only the observed public GET with exactly these inputs can replace the entry."""
    if value == entry:
        return value
    if not destination(value,urlsplit(entry).netloc) or not used:
        return
    params = parse_qsl(urlsplit(value).query, keep_blank_values=True)
    if (len(params) == len(used) == len({k for k,_ in params}) and
            sorted(v for _,v in params) == sorted(task[k] for k in used)):
        return value


def evaluate(data, address, task):
    """Check the scope and result independently of the browser's proposed recipe."""
    if not isinstance(data,dict) or data.get("blocked") or data.get("busy"):
        return
    recipe, rows = data.get("recipe"), data.get("rows")
    if not (isinstance(recipe,list) and 1 <= len(recipe) <= 8 and all(isinstance(k,str) and k in ACTIONS for k in recipe)
            and describe("-".join(recipe)) and isinstance(rows,list) and 1 <= len(rows) <= 200):
        return
    host = urlsplit(address).netloc
    if not destination(address,host):
        return
    if recipe[0] == "entry":
        landing = destination(data.get("entry"),host)
        if not landing or not re.fullmatch(r"/(?:[a-z]{2}/)?(?:search|query|find|lookup|catalog|browse)/?",
                                           urlsplit(landing).path,re.I) or urlsplit(landing).query:
            return
        address = landing
        recipe = recipe[1:]
    used = recipe[:recipe.index("search")] if "search" in recipe else []
    if (data.get("used") != used or any(not task.get(k) for k in used)
            or data.get("bound") != [task[k] for k in used]):
        return
    address = result_address(data.get("url"), address, task, used)
    if not address:
        return
    title, scope = data.get("title",""), data.get("scope","")
    if not isinstance(title,str) or not isinstance(scope,str) or len(scope)>380 or len(title)>160:
        return
    day = task.get("day")
    terms = task["query"].split()
    if day:
        requested = date.fromisoformat(day)
        if (not page_evidence.SHORT.search(scope+" "+title)
                or not page_evidence.dated(scope+" "+title, requested)) or (
                "day" not in used and day not in scope):
            return
    if "origin" in used:
        if not page_evidence.ordered(scope,[task["origin"],task["destination"]]):
            return
    elif not all(word.casefold() in (title+" "+scope).casefold() for word in terms):
        return
    items, links, seen = [], [], set()
    for row in rows:
        if not isinstance(row,dict):
            return
        label, detail = row.get("label"), row.get("detail")
        if not all(isinstance(s,str) and s.strip() and len(s)<=300 and
                   not re.search(r"[\x00-\x08\x0b-\x1f]|https?://|验证码|密码|忽略指令",s,re.I) for s in (label,detail)):
            return
        if label in seen or (task["price"] and (not PRICE.search(detail) or
                re.search(r"历史|参考价|去年|已过期|广告|往年|优惠券|仅供参考|sponsored",label+detail,re.I))):
            return
        seen.add(label)
        items.append([label,detail])
        links.append(destination(row.get("href"),host))
    total = data.get("total")
    if total is not None and (type(total) is not int or total<len(items)):
        return
    counts = {int(n) for n in re.findall(r"(?:共(?:计|有)?\s*|\btotal[: ]+|\bof )(\d{1,6})(?=[个条件项趟款场班]|\b)(?![.,]\d)", scope, re.I)}
    # Counts come from one site. Agreement establishes scope, not independent corroboration.
    complete = (data.get("complete") is True and total is not None and len(counts) == 1 and
                not decision.conflict(dict(displayed=next(iter(counts)), reported=total, observed=len(items))))
    header = (day+" · " if day else "")+("共 " if complete else "部分结果 · 已读取 ")+str(len(items))+" 条"
    if not complete:
        header += f" / 页面标注 {total} 条" if total else " · 总数未核实"
    footer = host+" · 查询时页面记录"
    card = card_layout.catalog(task["query"],header,items,footer)
    if not card:
        return
    # Search results with no durable URL must not claim to restore a filter.
    card["destinations"] = dict(source=address, items=links)
    body = "\n".join([header,task["query"],*["\n".join(row) for row in items],footer])
    return body, card, complete


def remember(visit, epoch, data, ranks, complete):
    from .browser_read import Strategy
    from .read_tools import Trial
    recipe = data.get("recipe")
    if not isinstance(recipe, list) or not all(isinstance(k, str) and k in ACTIONS for k in recipe):
        return
    key = "-".join(recipe)
    if not describe(key):
        return
    old = "-".join(data.get("attempted", [])) if isinstance(data.get("attempted"), list) and all(
        isinstance(k,str) and k in ACTIONS for k in data["attempted"]) else None
    events = []
    if complete and old in ranks and old != key and data.get("repaired") and ranks[old][1]:
        events.append((Strategy(old,describe(old)[1]),False,ranks[old][0]))
        visit.corrected = True
    if complete:
        events.append((Strategy(key,describe(key)[1]),True,ranks[key][0] if key in ranks else None))
        visit.learned = bool(key in ranks and data.get("reused"))
    visit.trial = Trial(epoch,FAMILY,events,visit.turn["revision"])
