"""Shared read-only task interpretation for owner speech and text."""
import re
import time
from . import language_terms as terms
from .brief_intent import city_name
from .device_location import weather_period


def weather_request(phrase):
    day, count = weather_period(phrase)
    # A day-specific request keeps the daily range unless it also asks for now.
    now = re.search("现在|当前|目前|此刻|实时", phrase)
    temperature = re.search("气温|温度|几度|多少度|摄氏度", phrase)
    current = (day == "今天" and count == 1 and not re.search("预报|最高|最低|未来|一周", phrase)
               and bool(now or ("今天" not in phrase and temperature)))
    return day, count, current


def city_slot(phrase, pending):
    """A complete city/weather question or a short answer to this call's clarification."""
    from .chat_search import COMMAND

    phrase = terms.normalize(phrase)
    if len(phrase) > 72 or blocked(phrase):
        return
    phrase = phrase.replace(",", "").replace("，", "")
    question = COMMAND.sub("", phrase, count=1)
    question = re.sub(r"^(?:请问|告诉我|我想知道)", "", question)
    when = r"(?:今天|明天|后天|现在|当前|此刻|目前|实时)"
    city_form = (r"(?:我(?:现在|目前|当前)?(?:在|所在的?城市是|的?位置是|这边是)|是|就在|那就查|城市是)?"
                 r"(?:(?:[一-鿿]{2,5}(?:自治区|省))|内蒙古)?([\u4e00-\u9fff]{2,8}?)市?")
    match = re.fullmatch(
        rf"(?:{when})?{city_form}的?(?:{when})?的?"
        rf"(?:天气(?:预报)?|气温|温度|几度|多少度)(?:{when})?"
        r"(?:怎么样|如何|(?:是|有)?(?:多少(?:摄氏)?度?|几(?:摄氏)?度))?(?:呢|呀|啊|吗)?",
        question)
    explicit = bool(match)
    if match:
        request = weather_request(question)
    elif pending and pending[0] > time.monotonic():
        match = re.fullmatch(city_form + r"(?:呢|啊|呀)?", phrase)
        request = pending[1]
    else:
        return
    if match:
        ask_place = re.search("天气|气温", question) or (
            re.search(r"(?:现在|当前|目前|此刻)(?:有|是)?(?:多少度|几度)", question)
            and not re.search(r"手机|电池|机器|处理器|烤箱|空调|房间|温度计|冰箱|角度|酒|水|体温|发烧", match[1]))
        return match[1], request, explicit and bool(ask_place)


def offline(phrase):
    return re.search(r"(?:不(?:允许|能|得|准|可|要|用|许)?|禁止|勿|别).{0,4}(?:联网|上网|外传|访问网络)"
                     r"|(?:只|仅)(?:允许)?(?:用|使用|在|限于?)(?:本机|本地)|离线(?:查询|查|模式|使用|回答)", phrase)


def blocked(phrase):
    return offline(phrase) or re.search(r"别|勿|不要|不用|不许|拒绝|翻译|每天|定时|转发|转述|告诉他|问她|问他|如果|假如|引用|"
                     r"禁止|不要|发送|发给|订阅|提醒|打开|关闭|为什么|你会|你能查|假设|能否|可以|会查|怎么查|"
                     r"街道|地址|口令|密码|验证码|手机温度|体温|水温|[「」“”《》]", phrase)


def spoken_city(phrase, pending, entries=()):
    slot = city_slot(phrase, pending)
    if slot:
        name, request, explicit = slot
        city = terms.place(name, entries)
        if city or explicit and city_name(name):
            return city, request
