"""Route explicit public lookups without passing conversation context to search."""
import json
import re
import unicodedata

from fastapi import HTTPException
from sqlalchemy import select, text as sql

from . import web_search
from .store import Record


# Bare city replies are only meaningful after a weather clarification in the same topic.
CITIES = frozenset("""
北京 上海 天津 重庆 广州 深圳 成都 杭州 武汉 南京 苏州 西安 长沙 郑州 青岛 宁波 东莞
无锡 佛山 合肥 福州 厦门 济南 大连 沈阳 长春 哈尔滨 石家庄 太原 南昌 昆明 贵阳 南宁
海口 三亚 兰州 西宁 银川 拉萨 乌鲁木齐 呼和浩特 珠海 香港 澳门 台北 东京 首尔 新加坡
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
WEATHER = re.compile(r"(?P<city>[\u4e00-\u9fff]{2,8}?)?市?(?P<day>今天|今日|明天|后天)?的?天气(?:预报|怎么样|如何)?$")
WEATHER_DAY_FIRST = re.compile(r"(?P<day>今天|今日|明天|后天)(?P<city>[\u4e00-\u9fff]{2,8}?)市?的?天气(?:预报|怎么样|如何)?$")
CLARIFY = "请单独告诉我要搜索的公开主题，例如「联网查 SwiftUI 文档」。"


def previous_weather_day(db, session_id, turn_id):
    with db.sessions() as session:
        prior = session.scalar(select(Record.payload).where(
            Record.scope == "owner", Record.kind == "turn", Record.id != turn_id,
            sql("coalesce(payload::jsonb->>'session_id', 'legacy') = :topic").bindparams(topic=session_id or "legacy"),
        ).order_by(Record.created_at.desc(), Record.id.desc()).limit(1))
    if prior:
        data = json.loads(prior)
        if not data.get("hidden_roles"):
            return (data.get("model_route") or {}).get("weather_day")
    return None


async def chat_reply(message, session_id, turn_id, db, router):
    phrase = unicodedata.normalize("NFKC", message).strip().rstrip("。?？!！").strip()
    city = phrase.removesuffix("市")
    command = COMMAND.match(phrase)
    if not command:
        if not re.fullmatch(r"[\u4e00-\u9fff]{2,8}|[A-Za-z][A-Za-z -]{1,24}", city) or PRIVATE.search(city):
            return None
        day = previous_weather_day(db, session_id, turn_id)
        if day and (city in CITIES or await router.public_search_keywords(city, city_only=True) == city):
            return await search_reply(f"{city} {day} 天气", router.transport)
        return None
    subject = phrase[command.end():].strip()
    if re.search(r"(?:不要|不用|禁止|勿|别|不允许).{0,4}(?:联网|上网|搜索|外传|发给)", subject):
        return "好的，这次查询会留在本机。", {}
    if not command["web"] and any(word in subject for word in ("记忆", "资料库", "聊天记录", "历史对话", "我的文件")):
        return None
    if not web_search.search_url() and not command["web"]:
        return None
    if not subject or len(subject) > 120 or PRIVATE.search(subject) or re.search(r"[，,。；;!?！？]", subject):
        return CLARIFY, {}
    weather = WEATHER_DAY_FIRST.fullmatch(subject) or WEATHER.fullmatch(subject)
    if weather:
        city, day = weather["city"] or "", weather["day"] or "今天"
        if city in ("今天", "今日", "明天", "后天"):
            day, city = city, ""
        if not city:
            return "你想查哪个城市的天气？", {"weather_day": day}
        if city in CITIES:
            return await search_reply(f"{city} {day} 天气", router.transport)
    if not web_search.search_url():
        return "这台 Fairy 尚未配置联网搜索服务。", {}
    keywords = await router.public_search_keywords(subject)
    if not keywords:
        return CLARIFY, {}
    return await search_reply(keywords, router.transport)


async def search_reply(keywords, transport):
    try:
        response = await web_search.search(keywords, transport)
    except HTTPException as exc:
        if exc.status_code != 503:
            raise
        return "联网搜索暂时不可用，请稍后重新查询。", {}
    hits = response["results"][:3]
    if not hits:
        reply = "搜索引擎暂未返回可用网页。"
    else:
        lines = [f"「{keywords}」的公开网页搜索结果："]
        for hit in hits:
            snippet = " ".join(hit["snippet"].split())[:240]
            lines.append("\n".join(filter(None, (hit["title"], snippet, hit["url"]))))
        reply = "\n\n".join(lines)
    if response["partial"]:
        reply += "\n\n部分搜索引擎暂未响应。"
    return reply, {"provider": "searxng", "result_count": len(hits)}
