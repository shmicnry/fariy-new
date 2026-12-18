"""Route explicit public lookups without passing conversation context to search."""
import asyncio
import json
import re
import unicodedata
from urllib.parse import urlsplit

from fastapi import HTTPException
from sqlalchemy import select, text as sql, tuple_

from . import web_search, weatherkit
from .brief_intent import city_name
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
    r"(?P<web>上网|联网|网上|在网上|在网络上)?\s*"
    r"(?:搜索|搜一搜|搜搜|搜|查询|查一查|查查|查找|查)(?:一下|下)?\s*[：:]?\s*"
)
PRIVATE = re.compile(
    r"[@/\\:=\n\r]|\d{7,}|[a-z0-9_-]{24,}|我[的家们]|同事|客户|内部|私人|私有|"
    r"病历|病史|密码|密钥|口令|账号|帐号|账户|手机号|身份证|住址|家庭地址|通讯录|"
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
CLARIFY = "请单独告诉我要搜索的公开主题，例如「联网查 SwiftUI 文档」。"


def previous_weather_request(db, session_id, turn_id):
    with db.sessions() as session:
        current = session.get(Record, turn_id)
        # Spoken weather follow-ups live only inside the active DuplexSession.
        # A text topic may survive a hang-up or be shared by different calls.
        if current is None or json.loads(current.payload).get("call_only"):
            return None
        prior = session.execute(select(Record.payload, Record.status).where(
            Record.scope == "owner", Record.kind == "turn",
            Record.status != "call_summary",
            sql("payload::jsonb#>>'{model_route,provider}' IS DISTINCT FROM 'reminder_due'"),
            tuple_(Record.created_at, Record.id) < (current.created_at, current.id),
            sql("coalesce(payload::jsonb->>'session_id', 'legacy') = :topic").bindparams(topic=session_id or "legacy"),
        ).order_by(Record.created_at.desc(), Record.id.desc()).limit(1)).first()
    if prior and prior.status == "completed":
        data = json.loads(prior.payload)
        if not data.get("hidden_roles") and not data.get("call_only"):
            route = data.get("model_route") or {}
            if route.get("weather_day"):
                return route
    return None


async def lookup(text, session_id, turn_id, db, router, forecasts, *, owner_text):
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
    return await chat_reply(text, session_id, turn_id, db, router, forecasts)


async def chat_reply(message, session_id, turn_id, db, router, forecasts):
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
    if not configured and not command["web"]:
        return None
    if not subject or len(subject) > 120 or PRIVATE.search(subject) or re.search(r"[，,。；;!?！？]", subject):
        return CLARIFY, {}
    if not configured:
        return "这台 Fairy 尚未配置联网搜索服务。", {}
    keywords = await router.public_search_keywords(subject)
    if not keywords:
        return CLARIFY, {}
    return await search_reply(keywords, router)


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


async def search_reply(keywords, router, weather=False):
    try:
        response = await web_search.search(keywords, router.transport)
    except HTTPException as exc:
        if exc.status_code != 503:
            raise
        return "联网搜索暂时不可用，请稍后重新查询。", {}
    hits = response["results"][:3]
    if not hits:
        reply = "搜索引擎暂未返回可用网页。"
    else:
        if weather:
            reply = f"暂时未能核实{keywords}的预报数据。可查看最新预报："
            used = [0]
        else:
            summary = await router.summarize_search(keywords, hits)
            if summary:
                reply, used = summary
            else:
                reply, used = "目前的网页摘要不足以给出可靠结论。可查看这个来源：", [0]
        links = []
        for i in used:
            url = hits[i]["url"].replace("(", "%28").replace(")", "%29").replace(" ", "%20")
            links.append(f"[{urlsplit(url).hostname}]({url})")
        reply += "\n\n来源：" + " · ".join(links)
    if response["partial"]:
        reply += "\n\n部分搜索引擎暂未响应。"
    return reply, {"provider": "searxng", "result_count": len(hits)}
