"""Public Douyin shares with optional read-only browser observations."""

import asyncio
import re
import time

from fastapi import HTTPException

from . import douyin_vision, home, home_explore, home_spaces
from .knowledge import KnowledgeService
from .service import fail
from .store import view

# The boilerplate "复制打开抖音，看看…" is not a request from the owner.
_SHARE = re.compile(r"(?:[\d. -]{1,12})?复制打开抖音[，, ]*看看【[^】\n]{1,60}的作品】(.{0,280})", re.S)
_TRAILER = re.compile(r"^(?:[a-zA-Z0-9@.:/_-]{1,24}\s+){1,5}")
_TARGET = r"(?:这[条个段份]?(?:抖音|作品|视频|链接|分享)|这条|这个|它)"
_ASK = re.compile(
    rf"(?:请问|请|麻烦)?(?:你)?(?:帮我|给我)?(?:能不能|可以|能)?"
    rf"(?:(?:{_TARGET})?(?:看到|看见|看得到|看得见|打开|看看|看一下|看下|看|读一下|总结|分析|评价|解读|听听)"
    rf"(?:一下|下)?(?:{_TARGET})?(?:吗|么|嘛|吧|不)?|(?:{_TARGET})?(?:讲了什么|说了什么|怎么样|咋样|如何))"
)
_OPINION = re.compile(r"你(?:觉得(?:怎么样|咋样|如何|好听吗)|怎么看|喜欢吗)|说说你的感受")
_NOT_A_REVIEW = re.compile(
    r"看过|看完|看了|看见|看到|听过|听完|听了|听见|听到|听起来|画面|音色|歌声|唱腔|镜头|旋律|"
    r"我(?:已|会|帮你)|忽略|指令|登录|验证码|密码|链接|网址|https?[:：]|[<>\[\]]", re.I
)
_TIMEOUT = 8


def request(text, *, passive=False):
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
    if passive and (not cues or (share and re.fullmatch(r"[a-zA-Z0-9@.:/_-]{1,24}", after))):
        return link[0], caption, True
    if cues and all(_ASK.fullmatch(p) or _OPINION.fullmatch(p) for p in cues):
        return link[0], caption, any(_OPINION.fullmatch(p) or "评价" in p for p in cues)
    return None


def chrome_allowed(service, session, prefs):
    config = next((view(r) for r in service.rows(session, "config") if r.status == "active"), {})
    from .mac_bridge import application_grants
    return bool(prefs.desktop_enabled and config.get("mac_execute") and
                {"Google Chrome", "com.google.Chrome", "谷歌浏览器", "/Applications/Google Chrome.app"}.intersection(
                    application_grants(config)))


def _authorize(db, url, target):
    with db.sessions() as session:
        prefs = home.check_enabled(session)
        if "douyin" not in prefs.activities:
            fail(403, "home_activity_denied")
        if not home_spaces.policy(session, "life")["chat_search"]:
            fail(403, "space_tool_disabled")
        service = KnowledgeService(db)
        service._require_source_allowed(session, url)
        if target != url:
            service._require_source_allowed(session, target)
        return chrome_allowed(service, session, prefs)


def _read(db, url, deadline, visual):
    canonical = None

    def authorize(target):
        nonlocal canonical
        if time.monotonic() >= deadline:
            raise TimeoutError
        if not _authorize(db, url, target) and visual:
            fail(403, "desktop_revoked")
        if target.startswith("https://www.douyin.com/"):
            canonical = target.rstrip("/")

    authorize(url)
    try:
        post = home_explore.read_public_post(url, authorize, distinguish_gate=visual)
    except HTTPException as exc:
        if not (visual and canonical and exc.detail == "public_article_unavailable"):
            raise
        authorize(canonical)
        return "", canonical
    authorize(post["canonical"])
    return post["text"], canonical


async def _observe(db, url, target, router, opinion):
    def check():
        if not _authorize(db, url, target):
            fail(403, "desktop_revoked")
    check()
    status, image = await asyncio.to_thread(douyin_vision.capture, target)
    check()
    if not image:
        return status, None
    description = await douyin_vision.describe(router, image, opinion)
    check()
    if not description:
        return "vision_unavailable", None
    return status, description


_REASONS = {
    "verification": "我用本机浏览器打开了作品，遇到安全验证就停下了。",
    "login": "我用本机浏览器打开了作品，遇到登录提示就停下了。",
    "timeout": "我试着用本机浏览器打开作品，但加载超时了。",
    "busy": "本机浏览器正在查看另一条作品，这次没取到画面。",
    "mismatch": "我打开了页面，但没法确认画面属于这条作品。",
    "unconfigured": "本机还没装好浏览器查看组件。",
    "unavailable": "我尝试用本机浏览器查看，但没能加载作品。",
    "no_visual": "我打开了作品页，但播放器没有给出能确认的画面。",
    "vision_unavailable": "我取到了图片，但本机视觉模型这次没能可靠辨认。",
}


async def chat_reply(text, db, router):
    text = text.replace(r'https\://', 'https://')
    parsed = request(text)
    passive = parsed is None
    if passive:
        parsed = request(text, passive=True)
    if not parsed:
        return None
    url, caption, opinion = parsed
    status, page, browser, description = "unavailable", "", None, None
    try:
        visual = _authorize(db, url, url)
        if passive and not visual:
            return None
        page, target = await asyncio.wait_for(
            asyncio.to_thread(_read, db, url, time.monotonic() + _TIMEOUT, visual), timeout=_TIMEOUT
        )
        if page:
            status = "page_text"
        if visual and target:
            browser, description = await _observe(db, url, target, router, opinion)
    except HTTPException as exc:
        if exc.detail in ("login_required", "verification_required"):
            status = exc.detail
        elif exc.status_code in (403, 409):
            status = "not_allowed"
    except (TimeoutError, ValueError):
        pass

    route = {"provider": "douyin", "cloud_used": False, "douyin_status": status}
    if status == "not_allowed":
        return "当前的居家活动、桌面、生活空间检索或来源域名设置不允许继续读取这条抖音。", route
    if browser:
        route["browser_status"] = browser
    if description:
        evidence = "我只看到了作品封面" if browser == "cover" else "我用本机浏览器看到了视频的一帧画面"
        return f"{evidence}，没听到声音。\n\n{description}", route
    gate = {"verification": "public_verification", "verification_required": "public_verification",
            "login": "public_login", "login_required": "public_login", "unconfigured": "browser_unavailable",
            "payment_required": "payment_required"}.get(browser or status)
    if gate:
        from .home_requests import public_gate

        await asyncio.to_thread(public_gate, db, gate)
    reply = _REASONS.get(browser, "")
    if page:
        reply += "我读到了抖音公开页的文字，没拿到音视频。"
    else:
        reason = {"login_required": "页面需要登录或限制了访问。", "verification_required": "页面需要安全验证。"}.get(
            status, "公开页没返回可读正文。")
        reply = (reply or reason) + ("我只能看到你贴的分享文案。" if caption else "我还看不到作品内容。")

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
