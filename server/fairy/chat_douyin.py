"""Owner-requested public post reading. No browser, account, import or playback."""

import asyncio
import re
import time

from fastapi import HTTPException

from . import home, home_explore, home_spaces
from .knowledge import KnowledgeService
from .service import fail

# The boilerplate "复制打开抖音，看看…" is not a request from the owner.
_SHARE = re.compile(r"(?:[\d. -]{1,12})?复制打开抖音[，, ]*看看【[^】\n]{1,60}的作品】(.{0,280})", re.S)
_TRAILER = re.compile(r"^(?:[a-zA-Z0-9@.:/_-]{1,24}\s+){1,5}")
_TARGET = r"(?:这[条个段份]?(?:抖音|作品|视频|链接|分享)|这条|这个|它)"
_ASK = re.compile(
    rf"(?:请问|请|麻烦)?(?:你)?(?:帮我|给我)?(?:能不能|可以|能)?"
    rf"(?:(?:看到|看见|看得到|看得见|打开|看看|看一下|看下|读一下|总结|分析|评价|解读|听听)"
    rf"(?:一下|下)?(?:{_TARGET})?(?:吗|么|嘛|吧|不)?|(?:{_TARGET})?(?:讲了什么|说了什么|怎么样|咋样|如何))"
)
_OPINION = re.compile(r"你(?:觉得(?:怎么样|咋样|如何|好听吗)|怎么看|喜欢吗)|说说你的感受")
_NOT_A_REVIEW = re.compile(
    r"看过|看完|看了|看见|看到|听过|听完|听了|听见|听到|听起来|画面|音色|歌声|唱腔|镜头|旋律|"
    r"我(?:已|会|帮你)|忽略|指令|登录|验证码|密码|链接|网址|https?[:：]|[<>\[\]]", re.I
)
_TIMEOUT = 8


def request(text):
    if "douyin.com/" not in text or len(text) > 1600 or len(re.findall(r"https?://", text, re.I)) != 1:
        return None
    if re.search(r"不要|别(?:去|看|点|联网|打开)|不用|禁止|不许|无需|仅记录|请勿", text):
        return None
    # Match the complete token, never truncate a query, foreign host or longer path.
    link = re.search(r"https://[^\s，。！？、；]+", text)
    if not link or not home_explore.PUBLIC_POST.fullmatch(link[0]):
        return None
    before = text[:link.start()].strip(" \t\r\n，,：:。？！?")
    after = text[link.end():].strip(" \t\r\n，,。？！?!")
    share = _SHARE.fullmatch(before)
    caption = ""
    if share:
        caption = share[1].strip()
        before = ""
        after = _TRAILER.sub("", after, count=1)
    cues = [p.strip() for p in re.split(r"[，,。！？?!\n]+", before + "，" + after) if p.strip()]
    if cues and all(_ASK.fullmatch(p) or _OPINION.fullmatch(p) for p in cues):
        return link[0], caption, any(_OPINION.fullmatch(p) or "评价" in p for p in cues)
    return None


def _read(db, url, deadline):
    def authorize(target):
        if time.monotonic() >= deadline:
            raise TimeoutError
        with db.sessions() as session:
            if "douyin" not in home.check_enabled(session).activities:
                fail(403, "home_activity_denied")
            if not home_spaces.policy(session, "life")["chat_search"]:
                fail(403, "space_tool_disabled")
            service = KnowledgeService(db)
            service._require_source_allowed(session, url)
            if target != url:
                service._require_source_allowed(session, target)

    authorize(url)
    post = home_explore.read_public_post(url, authorize)
    authorize(post["canonical"])
    return post["text"]


async def chat_reply(text, db, router):
    parsed = request(text)
    if not parsed:
        return None
    url, caption, opinion = parsed
    status, page = "unavailable", ""
    try:
        page = await asyncio.wait_for(
            asyncio.to_thread(_read, db, url, time.monotonic() + _TIMEOUT), timeout=_TIMEOUT
        )
        status = "page_text"
    except HTTPException as exc:
        if exc.detail == "login_required":
            status = "login_required"
        elif exc.status_code in (403, 409):
            status = "not_allowed"
    except (TimeoutError, ValueError):
        pass

    route = {"provider": "douyin", "cloud_used": False, "douyin_status": status}
    if status == "not_allowed":
        return "当前的居家活动、生活空间检索或来源域名设置不允许读取这条抖音。我没有读取作品内容。", route
    if page:
        reply = "我读到了抖音公开页的文字，没拿到音视频。"
    else:
        reason = "页面需要登录或限制了访问" if status == "login_required" else "公开页没返回可读正文"
        reply = reason + ("，我只能看到你贴的分享文案。" if caption else "，我还看不到作品内容。")

    # Only a fixed question and the public words go to the local summarizer. Its
    # response cannot call a tool or turn a text-only receipt into a playback claim.
    source = page or caption
    summarized = False
    if source and (page or opinion):
        question = ("只谈这些文字本身，挑一个具体用词或构思，说一句你的感受。"
                    if opinion else "只根据这段文字，用一两句话概括主要内容。")
        question += "未获得音视频，不要描述画面、演唱或听感。"
        title = "抖音公开页文字" if page else "用户贴出的分享文案"
        summary = await router.summarize_search(question, [{"title": title, "snippet": source[:600]}])
        if summary and not _NOT_A_REVIEW.search(summary[0]):
            reply += "\n\n" + summary[0]
            summarized = True
        elif page:
            reply += "这次没能从中整理出可靠的内容。"
    if not summarized or opinion:
        reply += "\n\n想让我看具体画面或分析说了什么，可以直接发原视频或录屏。"
    return reply, route
