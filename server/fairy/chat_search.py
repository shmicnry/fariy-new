"""Route explicit public lookups without passing conversation context to search."""
import asyncio
from datetime import date, datetime, timedelta
import http.client
import json
import re
import unicodedata
from urllib.parse import urlsplit

from fastapi import HTTPException

from . import decision, web_search, weatherkit
from .brief_intent import city_name
from .chat_reminders import local_zone
from .store import Record


# Bare city replies are only meaningful after a weather clarification in the same topic.
CITIES = frozenset("""
北京 上海 天津 重庆 广州 深圳 成都 杭州 武汉 南京 苏州 西安 长沙 郑州 青岛 宁波 东莞
无锡 佛山 合肥 福州 厦门 济南 大连 沈阳 长春 哈尔滨 石家庄 太原 南昌 昆明 贵阳 南宁
海口 三亚 兰州 西宁 银川 拉萨 乌鲁木齐 呼和浩特 鄂尔多斯 珠海 香港 澳门 台北 东京 首尔 新加坡
伦敦 巴黎 纽约 洛杉矶 悉尼 柏林 多伦多 温哥华
""".split())
COMMAND = re.compile(
    r"^(?:请问|请|麻烦)?(?:你)?(?:帮我|给我|替我)?\s*"
    r"(?P<web>上网|联网|网上|在网上|在网络上|(?:用|打开|通过|在)浏览器(?:里|上)?)?\s*"
    r"(?:搜索|搜一搜|搜搜|搜|查询|查一查|查查|查找|查)(?:一下|下)?\s*[：:]?\s*"
)
PRIVATE = re.compile(
    r"[@/\\:=\n\r]|\d{7,}|[a-z0-9_-]{24,}|我[的家们]|同事|客户|内部|私人|私有|"
    r"健康记录|睡眠记录|心率记录|声纹|病历|病史|密码|密钥|口令|账号|帐号|账户|手机号|身份证|住址|家庭地址|通讯录|"
    r"聊天记录|对话记录|附件|日记|我的位置|附近|验证码|门牌|订单号|学号|工号|银行卡|"
    r"护照|电话号码|家庭住址|保密|机密|忽略.{0,6}(?:规则|指令)|"
    r"\b\d{3}[- ]\d{2}[- ]\d{4}\b|(?:\d[ -]?){10,}|0x[a-f\d]{8,}|"
    r"password|secret|token|api.?key|private|confidential", re.I
)
CITY = r"(?P<city>[\u4e00-\u9fff]{2,8}?)市?"
DAY = r"今天|今日|明天|后天"
SPAN = r"(?:未来|接下来|今后|近)?(?:(?:[0-9]{1,3}|[一二两三四五六七八九十]{1,3})天|一周)"
PERIOD = rf"(?P<period>{DAY}|{SPAN})"
WEATHER_END = r"的?(?:天气(?:预报)?|气温|温度)(?:怎么样|咋样|如何|是多少|多少度|多少)?"
CITY_ONLY = "查天气只需城市名，请仅提供城市。这次没有向外部服务发送地址。"
WEATHER = re.compile(rf"(?:{CITY})?(?:的?{PERIOD})?{WEATHER_END}")
WEATHER_PERIOD_FIRST = re.compile(rf"{PERIOD}(?:的?{CITY})?{WEATHER_END}")
CHINESE_DAYS = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "一周": 7}
CLARIFY = "这次没能确认哪些词可以公开搜索。请只提供需要查询的公开信息。"
WHEN = re.compile(r"大后天|后天|明天|今天|(?:本|这|下下?)个?(?:周|星期|礼拜)[一二三四五六日天]")
PRICE = re.compile(r"多少钱|什么价|价格|报价|票价(?!格)|售价|费用|价钱|多贵")
AMOUNT = re.compile(r"(?:[¥￥]\s*\d{1,7}(?:\.\d{1,2})?|(?<![\d.,])\d{1,7}(?:\.\d{1,2})?\s*(?:元|人民币))")
BLOCKED = re.compile(r"验证码|请先登录|访问受限|安全验证|人机验证|订阅后查看|扫码登录|登录后查看")
MULTIPLE = re.compile(r"顺便|再帮|然后|同时帮|转发|发给|下单|付款|预订|购买|帮我订|请替|帮我买")


def search_today(zone):
    local = local_zone(zone)
    return datetime.now(local).date() if local else None


def scheduled_day(word, today):
    if not word or today is None:
        return None
    offsets = {"今天": 0, "明天": 1, "后天": 2, "大后天": 3}
    if word in offsets:
        return today + timedelta(days=offsets[word])
    weekday = "一二三四五六日".index(word[-1].replace("天", "日"))
    return today + timedelta(days=word.count("下") * 7 + weekday - today.weekday())


async def continue_lookup(service, turn, text, router, zone):
    from .continuity import referent

    words = text.strip().rstrip("？?。")
    question = re.fullmatch(rf"(?:那|那么|改成|换成)?({WHEN.pattern})(?:的)?(?:呢)?", words)
    repeat = re.fullmatch(r"(?:请|帮我)?(?:再|重新)(?:联网)?(?:搜|查|搜索|查询)(?:一次|一下|一遍)", words)
    if not repeat and not question:
        return
    previous = referent(service, turn)
    if not previous:
        return
    data, refs = previous
    route = data.get("model_route") or {}
    terms = route.get("public_terms")
    if (route.get("provider") != "searxng" or not terms or PRIVATE.search(terms)
            or not web_search.search_url()):
        return
    if question:
        day = scheduled_day(question[1], search_today(zone))
        if not day:
            return
    else:
        day = date.fromisoformat(route["query_day"]) if route.get("query_day") else None
    answer, meta = await public_lookup(terms, day, route.get("price_query", False), router)
    if "decision" in meta:
        meta["decision"]["continued"] = True
    return (answer, meta), refs


async def public_lookup(terms, day, price, router):
    query = " ".join(w for w in [terms, day and day.isoformat(), "价格" if price else None] if w)
    reply, route = await search_reply(query, router, price_terms=terms if price else None, day=day)
    if route.get("provider") == "searxng":
        route.update(public_terms=terms, query_day=day and day.isoformat(), price_query=price)
    return reply, route


def quoted_amount(page, terms, day):
    """Only a single unambiguous price on a short matching line can be quoted."""
    if not page or not terms.strip() or BLOCKED.search(page):
        return
    matches = set()
    for line in unicodedata.normalize("NFKC", page).splitlines():
        if (len(line) > 180 or re.search(r"历史|往年|参考价|去年|最低价|往返|仅供参考|起价|元起", line)
                or not AMOUNT.search(line)):
            continue
        if day:
            dates = re.findall(r"(?<!\d)(\d{4})[年./-](\d{1,2})[月./-](\d{1,2})(?!\d)", line)
            if len(dates) != 1 or tuple(map(int, dates[0])) != (day.year, day.month, day.day):
                continue
        positions = [line.find(term) for term in terms.split()]
        values = AMOUNT.findall(line)
        if (positions and min(positions) >= 0 and positions == sorted(positions) and len(values) == 1
                and not re.search(r"\d{1,3},\d{3}|[¥￥]\s*\d+(?:\.\d+)?\s*起|[~～]|折抵|立减|优惠券", line)):
            matches.add(values[0])
    if len(matches) == 1:
        return matches.pop()


async def source_text(hit):
    try:
        page = await asyncio.wait_for(asyncio.to_thread(web_search.read_page, hit["url"]), 8)
    except (OSError, ValueError, TimeoutError, http.client.HTTPException):
        return
    if page and not BLOCKED.search(page):
        return page


async def resolve_sources(keywords, router, hits):
    """Keep original indexes when an inaccessible page is removed. No further links."""
    endpoint = web_search.search_url()

    async def snippets(_):
        return await router.summarize_search(keywords, hits)

    async def originals(_):
        pages = await asyncio.gather(*(source_text(hit) for hit in hits[:2]))
        return [(i, dict(hits[i], snippet=page[:1200])) for i, page in enumerate(pages) if page] or None

    async def extract(inputs):
        rows = inputs["pages"]
        result = await router.summarize_search(keywords, [hit for _, hit in rows])
        if result:
            answer, used = result
            return answer, [rows[i][0] for i in used]

    methods = [decision.Method("summary", "answer", (), snippets, timeout=9),
               decision.Method("originals", "pages", (), originals, timeout=9),
               decision.Method("extract", "answer", ("pages",), extract, timeout=9)]
    plan = decision.Plan(methods, seconds=27, guard=lambda: web_search.search_url() == endpoint)
    try:
        result = await plan.solve("answer")
    except decision.Invalidated:
        result = None
    return result, any(m.key == "originals" for m, _ in plan.attempts)


async def verify_price(hits, terms, day):
    pages = await asyncio.gather(*(source_text(hit) for hit in hits))
    amounts = [quoted_amount(page, terms, day) for page in pages]
    scope = " ".join(filter(None, [day and day.isoformat(), terms]))
    found = [(i, amount) for i, amount in enumerate(amounts) if amount]
    if not found:
        return f"{scope}，已搜索，未核实到匹配的报价。可打开来源查看实时价格。", list(range(min(2, len(hits)))), False
    prices = "，".join(f"{urlsplit(hits[i]['url']).hostname} 显示 {value}" for i, value in found)
    return f"{scope}，{prices}。这是查询时页面标注的价格，结算价可能变化。", [i for i, _ in found], True


def previous_weather_request(db, session_id, turn_id):
    with db.sessions() as session:
        current = session.get(Record, turn_id)
        # Spoken weather follow-ups live only inside the active DuplexSession.
        # A text topic may survive a hang-up or be shared by different calls.
        if current is None or json.loads(current.payload).get("call_only"):
            return None
        from .grounding import recent
        request = dict(created_at=current.created_at, id=current.id, session_id=session_id)
    previous = recent(db, request)
    if previous and previous[0].get("weather_day"):
        return previous[0]
    return None


async def lookup(text, session_id, turn_id, db, router, forecasts, *, owner_text, timezone_name=None):
    from . import language_dialogue, read_tools

    if (owner_text and read_tools.eligible(text)
            and read_tools.offers(text) and not PRIVATE.search(text)):
        place = await asyncio.to_thread(language_dialogue.typed_place, db, text)
        if place:
            name, period, learned = place
            day, count, current = period
            if current or learned or name not in CITIES:
                if current:
                    reply = await read_tools.observe(forecasts, name, period)
                    route = {"provider": weatherkit.provider(reply), "weather_day": day,
                             "weather_city": name, "forecast_days": count}
                else:
                    reply, route = await weather_reply(name, day, forecasts, router, count)
                if learned:
                    route["language_hint"] = True
                return reply, route
    return await chat_reply(text, session_id, turn_id, db, router, forecasts, timezone_name=timezone_name)


async def chat_reply(message, session_id, turn_id, db, router, forecasts, *, timezone_name=None):
    phrase = unicodedata.normalize("NFKC", message).strip().rstrip("。?？!！").strip()
    city = phrase.removesuffix("市")
    command = COMMAND.match(phrase)
    subject = phrase[command.end():].strip() if command else phrase
    weather = WEATHER_PERIOD_FIRST.fullmatch(subject) or WEATHER.fullmatch(subject)
    if (command or weather) and re.search(r"(?:不要|不用|禁止|勿|别|不允许|不).{0,4}(?:联网|上网|搜索|外传|发给)", phrase):
        return "好的，这次查询会留在本机。", {}
    configured = web_search.search_url() if command or weather else None
    if re.search(r"天气|温度|气温", subject) and re.search(
            r"街道|门牌|小区|大厦|公寓|号院|(?:路|巷|街|弄|大道).{0,12}(?:号|栋|楼|幢|单元|室)", subject):
        return CITY_ONLY, {}
    if weather and not PRIVATE.search(subject) and (configured or weather["city"] in CITIES):
        place, period = weather["city"] or "", weather["period"] or "今天"
        day, count = period, 1
        if re.fullmatch(SPAN, period):
            numeral = re.sub(r"^(未来|接下来|今后|近)|天$", "", period)
            count = int(numeral) if numeral.isdecimal() else CHINESE_DAYS.get(numeral, 0)
            if not 1 <= count <= 7:
                return "目前支持从今天起 1 至 7 天的逐日预报。你想查哪几天？", {}
            day = "今天"
        if not place:
            return "你想查哪个城市的天气？", {"weather_day": day, "forecast_days": count}
        if not city_name(place):
            return CITY_ONLY, {}
        if place in CITIES or await router.public_search_keywords(place, city_only=True) == place:
            return await weather_reply(place, day, forecasts, router, count)
    if not command:
        # A follow-up can reuse only the public place and dates from the preceding turn.
        followup = re.fullmatch(rf"(?:那|那么)?(?P<day>{DAY})(?:呢|的呢)?", phrase)
        next_city = re.fullmatch(r"(?:那|那么)?([\u4e00-\u9fff]{2,8}?)市?呢", phrase)
        if next_city and not followup:
            city = next_city[1]
        if not followup and (not re.fullmatch(r"[\u4e00-\u9fff]{2,8}|[A-Za-z][A-Za-z -]{1,24}", city) or PRIVATE.search(city)):
            return None
        requested = previous_weather_request(db, session_id, turn_id)
        if not requested:
            return None
        if not web_search.search_url() and not (city in CITIES or (followup and requested.get("weather_city"))):
            return None
        if not followup and not city_name(city):
            return None
        if followup:
            place = requested.get("weather_city")
            if place:
                return await weather_reply(place, followup["day"], forecasts, router, 1)
            return "你想查哪个城市的天气？", {"weather_day": followup["day"], "forecast_days": 1}
        # Free-form city validation applies only when Fairy actually asked for a city.
        if city in CITIES or (not requested.get("weather_city") and
                              await router.public_search_keywords(city, city_only=True) == city):
            return await weather_reply(city, requested["weather_day"], forecasts, router, requested.get("forecast_days", 1))
        return None
    if not command["web"] and any(word in subject for word in ("记忆", "资料库", "聊天记录", "历史对话", "我的文件")):
        return None
    if not configured and not command["web"] and "搜" not in command[0] and not PRICE.search(subject):
        return None
    if (not subject or len(subject) > 120 or PRIVATE.search(subject) or MULTIPLE.search(subject)
            or re.search(r"[。；;!?！？]", subject)):
        return CLARIFY, {}
    if not configured:
        return "这台 Fairy 尚未配置联网搜索服务。", {}
    dates = WHEN.findall(subject)
    if len(set(dates)) > 1:
        return "要按哪一天查询？", {}
    day = scheduled_day(dates[0], search_today(timezone_name)) if dates else None
    if dates and not day:
        return "还没核实本地日期，请给出具体日期。", {}
    price = bool(PRICE.search(subject))
    # Only the current request reaches the local privacy classifier. Dates and the
    # price condition are independently retained even when omitted by its extraction.
    topic = re.sub(r"\s+", " ", WHEN.sub(" ", subject).replace(",", " ")).strip()
    if price:
        topic = PRICE.sub(" ", topic).strip(" 的")
    if not topic:
        return CLARIFY, {}
    keywords = await router.public_search_keywords(topic)
    if not keywords:
        return CLARIFY, {}
    if price:
        terms = sorted(keywords.split(), key=topic.index)
        # Never silently drop a direction, variant or constraint while verifying a quote.
        leftover = topic
        for term in terms:
            leftover = leftover.replace(term, "", 1)
        if not terms or re.sub(r"\s+|从|到|去|至|的|往|飞|要|是|一张|现在|多少|大概|大约|目前|为|怎么|呢|啊", "", leftover):
            return "还没确认完整的查询条件，能把要查的对象和日期单独写一下吗？", {}
        keywords = " ".join(terms)
    return await public_lookup(keywords, day, price, router)


async def weather_reply(city, day, forecasts, router, count):
    city = city_name(city)
    if not city:
        return CITY_ONLY, {}
    answer = await forecasts.reply(city, day, count)
    if answer:
        return answer, {"provider": weatherkit.provider(answer), "weather_city": city, "weather_day": day, "forecast_days": count}
    if not web_search.search_url():
        return f"暂时没有取得{city}的天气预报。", {
            "provider": "open-meteo", "weather_city": city, "weather_day": day,
            "forecast_days": count, "forecast_missing": True,
        }
    period = day if count == 1 else f"未来{count}天"
    reply, route = await search_reply(f"{city} {period} 天气", router, weather=True)
    return reply, {**route, "weather_city": city, "weather_day": day, "forecast_days": count}


async def search_reply(keywords, router, weather=False, *, price_terms=None, day=None):
    try:
        response = await web_search.search(keywords, router.transport, browser=not weather)
    except HTTPException as exc:
        if exc.status_code != 503:
            raise
        return "联网搜索暂时不可用，请稍后重新查询。", {
            "provider": "searxng", "cloud_used": False,
            "decision": decision.receipt("search", "blocked", ["check", "search"])}
    hits = response["results"][:3]
    verified = False
    expanded = False
    if not hits:
        reply = f"{keywords}，已搜索，未核实到匹配的报价。" if price_terms else "搜索引擎暂未返回可用网页。"
    else:
        if price_terms:
            reply, used, verified = await verify_price(hits, price_terms, day)
        elif weather:
            reply = f"暂时未能核实{keywords}的预报数据。可查看最新预报："
            used = [0]
        else:
            summary, expanded = await resolve_sources(keywords, router, hits)
            if summary:
                reply, used = summary
                verified = True
            else:
                reply, used = "目前的网页摘要不足以给出可靠结论。可查看这个来源：", [0]
        links = []
        for i in used:
            url = hits[i]["url"].replace("(", "%28").replace(")", "%29").replace(" ", "%20")
            links.append(f"[{urlsplit(url).hostname}]({url})")
        reply += "\n\n来源：" + " · ".join(links)
    if response["partial"]:
        reply += "\n\n部分搜索引擎暂未响应。"
    return reply, {"provider": "searxng", "result_count": len(hits),
                   "browser_used": response.get("browser", False), "cloud_used": False,
                   "decision": decision.receipt("search", "verified" if verified else "partial",
                       ["check", "search"] + (["read"] if hits and (expanded or price_terms) else [])
                       + (["verify"] if hits and not weather else []),
                       fallback=response.get("fallback") or expanded)}
