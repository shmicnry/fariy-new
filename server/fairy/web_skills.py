"""Compose public read methods from observation. No URLs, values, selectors or code in skills."""
import re
from datetime import date
from urllib.parse import parse_qsl, unquote, urlsplit

from . import card_layout, decision, growth, method_memory, page_evidence
from .link_fetch import validate_url

FAMILY = "web_list"
ACTIONS = dict(index="按行号双向复核",entry="查找入口",query="关键词", origin="起点", destination="终点", day="日期", search="查询",
               lines="按行读取", definition="名称与值", section="小节", table="表格", article="独立条目", list="列表", group="重复分组", next="翻页", scroll="滚动")
PLAN = re.compile(r"table-index|(?:entry-)?(?:(?:query|origin-destination)(?:-day)?-search-)?(?:table|article|list|group|definition|section|lines)(?:-(?:next|scroll)){0,2}")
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
        seen = host in data["origins"]
        if local := data.get("by_origin", {}).get(host):
            rank,wins,losses = local
        if (not describe(data["method"]) or data.get("version")!="1" or rank.paused
                or not wins or not data["origins"]):
            continue
        ranked.append((data["method"],rank,losses,wins,seen))
    return {k:(v,seen) for k,v,_,_,seen in sorted(ranked,key=lambda item:(not item[4],bool(item[2]),-item[1].score,-item[3]))}


def hints(ranks):
    # Search, direct reads and indexed grids are different workflows. The
    # browser can select one only after observing the actual form and region.
    # Keep the best recipe per prefix and shape. Pagination is always observed.
    methods = {}
    for key in ranks:
        if describe(key):
            steps = key.split("-")
            methods.setdefault(tuple(k for k in steps if k not in ("scroll", "next")), steps)
    return list(methods.values())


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


def _spans_verified(source, proof):
    """Rebuild logical rows from physical cells plus rowspan declarations."""
    if not isinstance(source, dict) or not isinstance(proof, list):
        return False
    raw, spans = source.get("physical"), source.get("spans")
    if not (isinstance(raw, list) and len(raw) == len(proof) and isinstance(spans, list)
            and 1 <= len(spans) <= 24 * len(raw)):
        return False
    lengths = {}
    for entry in spans:
        if not (isinstance(entry, list) and len(entry) == 3 and all(type(n) is int for n in entry)):
            return False
        row, col, count = entry
        if not (0 <= row <= len(raw)-count and 0 <= col < 24 and 2 <= count <= 256
                and (row, col) not in lengths):
            return False
        lengths[row, col] = count
    carry = {}
    for i, cells in enumerate(raw):
        if not (isinstance(cells, list) and 1 <= len(cells) <= 24 and
                all(isinstance(v, str) and len(v) <= 2000 for v in cells)):
            return False
        carry = {c: pair for c, pair in carry.items() if i < pair[1]}
        occupied = {c: v for c, (v, _) in carry.items()}
        col = 0
        for value in cells:
            while col in occupied:
                col += 1
            if col >= 24:
                return False
            occupied[col] = value
            if duration := lengths.pop((i, col), None):
                carry[col] = (value, i + duration)
        if max(occupied) >= len(occupied) or [occupied[k] for k in range(len(occupied)) if occupied[k]] != proof[i]:
            return False
    return not lengths


def table_verified(proof, items, sections=None):
    """Require every visible cell in order, allowing a column heading per line."""
    if not isinstance(proof, list) or not items or len(proof) != len(items):
        return False
    singleton = [n for n,row in enumerate(proof,1) if isinstance(row, list) and len(row)==1]
    if sections is not None:
        if not isinstance(sections, dict):
            return False
        width, ordinals = sections.get("width"), sections.get("ordinals")
        if "physical" in sections and sections["physical"] is not True:
            return False
        if not (type(width) is int and 2 <= width <= 24 and (singleton or sections.get("physical"))
                and ordinals == singleton
                and all(type(i) is int for i in ordinals)
                and all(isinstance(row,list) and len(row) <= width for row in proof)):
            return False
    elif singleton and len(singleton) != len(items):
        return False
    for n, (row, (label, detail)) in enumerate(zip(proof, items, strict=True), 1):
        if isinstance(row, list) and len(row) == 1:
            if not (label == f"#{n}" and row == [detail] and isinstance(detail, str)
                    and detail.strip() and len(detail) <= 2000):
                return False
            continue
        if (not isinstance(row, list) or not 2 <= len(row) <= 24 or row[0] != label
                or not all(isinstance(v, str) and v.strip() and len(v) <= 2000 for v in row)):
            return False
        lines = detail.splitlines()
        if len(lines) != len(row)-1 or any(line != v and not line.endswith(" "+v)
                                           for line, v in zip(lines, row[1:], strict=True)):
            return False
    return True


def indexed_table(data, task):
    """An exact reverse traversal can certify this grid, never the entire site."""
    if (not task or task["price"] or task.get("day") or data.get("recipe") != ["table", "index"]
            or data.get("diagnosis") != "indexed" or data.get("complete") or data.get("multiple")
            or data.get("total") is not None or data.get("title") != task["query"]):
        return False
    proof, rows = data.get("indexProof"), data.get("rows")
    if not isinstance(proof,dict) or not isinstance(rows,list) or not 1 <= len(rows) <= 1000:
        return False
    count, headers = proof.get("count"), proof.get("headers")
    order, cells = proof.get("order"), proof.get("cells")
    if not (type(count) is int and type(headers) is int and 0 <= headers < count <= 1001
            and count-headers == len(rows) and isinstance(order,list) and all(type(i) is int for i in order)
            and order == list(range(headers+1,count+1)) and isinstance(cells,list) and len(cells)==len(rows)
            and isinstance(cells[0],list) and 2 <= len(cells[0]) <= 24):
        return False
    return all(isinstance(row,dict) and isinstance(row.get("detail"),str)
               and isinstance(fields,list) and len(fields)==len(cells[0])
               and all(isinstance(f,str) and f.strip() for f in fields)
               and [row.get("label"), *row["detail"].split("\n")] == fields
               for row,fields in zip(rows,cells,strict=True))


def _regions(data, task):
    """Bind a named table or a family of matching sections to the delivered values."""
    groups, proof = data.get("regionProof"), data.get("tableProof")
    if (not isinstance(groups, list) or not 1 <= len(groups) <= 16
            or not isinstance(proof, list) or data.get("recipe") != ["table"]
            or task["price"] or task.get("day") or data.get("total") is not None or data.get("complete")
            or data.get("diagnosis") != "unknown_total"
            or any(k in data for k in ("spanProof","sectionProof","excluded","indexProof"))
            or len(groups)>1 and data.get("multiple") is not True):
        return

    def words(value):
        return {v for v in re.split(r"[\s,，、|]+",value.casefold()) if v}

    def safe(value):
        return (isinstance(value,str) and 1 <= len(value) <= 100 and value.strip() == value and
                not re.search(r"[\x00-\x1f\u202a-\u202e\u2066-\u2069]|https?://|验证码|密码|忽略指令",value,re.I))

    requested = words(task["query"])
    titles, names, schema = [], set(), None
    for group in groups:
        if not isinstance(group,dict):
            return
        name, headers, count = group.get("name"),group.get("headers"),group.get("count")
        if not ((name == "" and len(groups)==1 or safe(name)) and name.casefold() not in names
                and type(count) is int and 1 <= count <= len(proof) - len(titles)
                and isinstance(headers,list) and 2 <= len(headers) <= 24 and all(map(safe,headers))
                and len(set(headers))==len(headers) and (schema is None or headers == schema)):
            return
        labels = [words(s) for s in [name,*headers] if s]
        if task["query"] != data.get("title","").strip() and not (
                requested <= set.union(*labels) and any(label <= requested for label in labels)):
            return
        schema = headers
        names.add(name.casefold())
        titles.extend([name]*count)
    if len(titles)!=len(proof) or len(proof)!=len(data["rows"]):
        return
    for row, delivered in zip(proof,data["rows"],strict=True):
        if not (isinstance(row,list) and len(row)==len(schema) and all(isinstance(v,str) for v in row)
                and isinstance(delivered,dict) and delivered.get("label")==row[0]
                and delivered.get("detail")=="\n".join(k+" "+v for k,v in zip(schema[1:],row[1:],strict=True))):
            return
    return titles


def evaluate(data, address, task):
    """Check the scope and result independently of the browser's proposed recipe."""
    if not isinstance(data,dict) or data.get("blocked") or data.get("busy"):
        return
    recipe, rows = data.get("recipe"), data.get("rows")
    if not (isinstance(recipe,list) and 1 <= len(recipe) <= 8 and all(isinstance(k,str) and k in ACTIONS for k in recipe)
            and describe("-".join(recipe)) and isinstance(rows,list) and 1 <= len(rows) <= (200 if task["price"] else 10000)):
        return
    host = urlsplit(address).netloc
    if not destination(address,host):
        return
    if recipe[0] == "entry":
        landing = destination(data.get("entry"),host)
        if not landing or urlsplit(landing).query:
            return
        path = urlsplit(landing).path
        if "entryLabel" in data:
            if (task["price"] or task.get("day") or "search" in recipe or data["entryLabel"] != task["query"]
                    or not isinstance(data.get("title"),str) or task["query"] not in data["title"]
                    or not re.fullmatch(r"/(?:[a-z0-9_-]{1,50}/){0,3}(?:(?:catalog|directory|list|results|browse|index)/?|[a-z0-9_-]{1,64}\.html?)",path,re.I)
                    or re.search(r"private|account|upload|register|confirm|signout|order",path,re.I)):
                return
        elif not re.fullmatch(r"/(?:[a-z]{2}/)?(?:search|query|find|lookup|catalog|browse)/?",path,re.I):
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
    titles = None
    if "regionProof" in data:
        titles = _regions(data,task)
        if not titles:
            return
    if day:
        requested = date.fromisoformat(day)
        if (not page_evidence.SHORT.search(scope+" "+title)
                or not page_evidence.dated(scope+" "+title, requested)) or (
                "day" not in used and day not in scope):
            return
    if "origin" in used:
        if not page_evidence.ordered(scope,[task["origin"],task["destination"]]):
            return
    elif not titles and not all(word.casefold() in (title+" "+scope).casefold() for word in terms):
        return
    # Limit expansion to compact non-price tables. Keep labels and large lists bounded.
    detail_limit = card_layout.catalog_detail_limit(len(rows)) if not task["price"] and "table" in recipe else 300
    items, links, seen = [], [], set()
    for row in rows:
        if not isinstance(row,dict):
            return
        label, detail = row.get("label"), row.get("detail")
        if not all(isinstance(s,str) and s.strip() and len(s)<=limit and
                   not re.search(r"[\x00-\x08\x0b-\x1f]|https?://|验证码|密码|忽略指令",s,re.I) for s,limit in ((label,300),(detail,detail_limit))):
            return
        if (task["price"] and (not PRICE.search(detail) or
                re.search(r"历史|参考价|去年|已过期|广告|往年|优惠券|仅供参考|sponsored",label+detail,re.I))):
            return
        seen.add(label)
        items.append([label,detail])
        links.append(destination(row.get("href"),host))
    total = data.get("total")
    excluded = data.get("excluded")
    redacted = data.get("redacted")
    if redacted is not None:
        marker = "〔链接已省略〕"
        if (type(redacted) is not int or redacted < 1
                or sum(line.endswith(marker) for _,detail in items for line in detail.splitlines()) != redacted
                or any(marker in row["detail"] and row.get("href") for row in rows)):
            return
    if excluded is not None and not (type(excluded) is int and 0 < excluded <= 1002 - len(items)):
        return
    partial = ((excluded is not None or redacted is not None)
               and data.get("diagnosis") == "incomplete" and not data.get("complete")
               and title.strip() == task["query"] and data.get("recipe") == ["table"])
    ordered = (not task["price"] and not day and total is None and recipe == ["table"]
               and (partial or data.get("diagnosis") in (None, "unknown_total"))
               and table_verified(data.get("tableProof"), items, data.get("sectionProof")))
    if "sectionProof" in data and (not ordered or partial or "spanProof" in data
                                   or not isinstance(data["sectionProof"], dict)):
        return
    if titles and not ordered:
        return
    if "spanProof" in data and (not ordered or partial or not _spans_verified(data["spanProof"], data["tableProof"])):
        return
    if (excluded is not None or redacted is not None) and not (partial and ordered):
        return
    indexed = indexed_table(data, task)
    if ("index" in recipe or "indexProof" in data) and not indexed:
        return
    if (len(items) > 1000 or len(seen) != len(items)) and not (ordered or indexed):
        return
    if total is not None and (type(total) is not int or total<len(items)):
        return
    counts = {int(n) for n in re.findall(r"(?:共(?:计|有)?\s*|\btotal[: ]+|\bof )(\d{1,6})(?=[个条件项趟款场班]|\b)(?![.,]\d)", scope, re.I)}
    # Counts come from one site. Agreement establishes scope, not independent corroboration.
    complete = (data.get("complete") is True and total is not None and len(counts) == 1 and
                not decision.conflict(dict(displayed=next(iter(counts)), reported=total, observed=len(items))))
    header = (day+" · " if day else "")+("共 " if complete else "部分结果 · 已读取 ")+str(len(items))+" 条"
    if ordered:
        subset = "多表中选取一张 · " if data.get("multiple") else ""
        if titles:
            n = len(data["regionProof"])
            if n > 1:
                subset = f"{n} 个分组 · "
                items = [[f"{group} · {label}",detail] for group,(label,detail) in zip(titles,items,strict=True)]
            elif titles[0]:
                subset = titles[0]+" · "
        header = f"本页表格 · {subset}已逐行核对 {len(items)} 条"
        if "spanProof" in data:
            header += " · 已核实跨行关系"
        elif data.get("sectionProof",{}).get("physical"):
            header += " · 仅显示原单元格，跨行关系未核实"
        if excluded:
            header = f"本页表格 · {subset}已核对 {len(items)} 条 · 另有 {excluded} 行未纳入"
        if redacted:
            header = f"本页表格 · {subset}已读取 {len(items)} 条 · {redacted} 处链接已省略" + (
                f" · 另有 {excluded} 行未纳入" if excluded else "")
    if indexed:
        header = f"本页动态表 · 已按行号双向核对 {len(items)} 条"
    if not complete:
        header += f" / 页面标注 {total} 条" if total else " · 总数未核实"
    if data.get("diagnosis") == "display_limit" and not complete:
        header += " · 达到读取上限"
    footer = host+" · 查询时页面记录"
    card = card_layout.catalog(task["query"][:100],header,items,footer)
    if not card:
        return
    # Search results with no durable URL must not claim to restore a filter.
    card["destinations"] = dict(source=address, items=links)
    body = "\n".join([header,task["query"],*["\n".join(row) for row in items],footer])
    return body, card, complete


def scoped_table(data, task):
    # Only the extraction technique may transfer. A partial search or a
    # multi-page selection cannot teach a navigation path or a result count.
    if (not task or task["price"] or task.get("day") or data.get("multiple") or data.get("excluded") is not None
            or data.get("redacted") is not None
            or ("sectionProof" in data and (not isinstance(data["sectionProof"],dict)
                                            or data["sectionProof"].get("physical")))
            or data.get("recipe") != ["table"]
            or data.get("total") is not None or data.get("diagnosis") not in (None, "unknown_total")):
        return False
    if "spanProof" in data and not _spans_verified(data["spanProof"], data.get("tableProof")):
        return False
    rows = data.get("rows", [])
    return table_verified(data.get("tableProof"), [(r["label"], r["detail"]) for r in rows], data.get("sectionProof"))


def remember(visit, epoch, data, ranks, complete, *, task=None):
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
    verified_table = not complete and (scoped_table(data, task) or indexed_table(data, task))
    if verified_table and data.get("reconciled") is True:
        visit.corrected = True
    if complete or verified_table:
        if old in ranks and old != key and data.get("repaired") is True:
            visit.corrected = True
            if ranks[old][1]:  # A transfer is tentative until it succeeds at this source.
                events.append((Strategy(old,describe(old)[1]),False,ranks[old][0]))
        events.append((Strategy(key,describe(key)[1]),True,ranks[key][0] if key in ranks else None))
        visit.learned = key in ranks and old == key and data.get("reused") is True
    visit.trial = Trial(epoch,FAMILY,events,visit.turn["revision"])
