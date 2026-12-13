"""Describe actions available through this chat using the current service configuration."""
import re
import unicodedata


OVERVIEW = re.compile(
    r"(?:fairy[,，、 ]*)?(?:请问|告诉我)?(?:你|fairy)?(?:现在|目前|具体|到底|一般)?"
    r"(?:都)?(?:能|会|可以|能够)(?:帮我|帮忙|为我)?(?:都)?(?:做|干|做些|做点|干点)?(?:什么|啥)"
    r"|(?:你|fairy)?(?:现在|目前)?(?:都)?(?:有|具备|支持)(?:哪些|什么|啥)(?:功能|能力)"
    r"|(?:介绍一下|说说)(?:你|fairy)的(?:功能|能力)"
    r"|what can you do(?: for me)?", re.IGNORECASE
)

# Only whole questions take the local path. Commands, quotations and requests to
# contact other people must keep their original routing.
_CONTACT_CHARS = str.maketrans("妳會來嗎動聯繫發對話給開關", "你会来吗动联系发对话给开关")
_CHAT = r"(?:聊聊天|聊两句|聊天|说话|聊聊)"
_CONTACT = (
    rf"(?:主动(?:一点)?|自己(?:主动)?|先)(?:来)?(?:找我{_CHAT}?|联系我|(?:跟|和)我{_CHAT}|"
    r"(?:给我|向我)?发(?:一?[个条])?消息|发起(?:对话|聊天)|开口|聊天)"
    rf"|来找我{_CHAT}?|主动联系"
)
_CONTACT_QUESTION = re.compile(
    r"(?:fairy[,、\s]*)?(?:请问)?(?:"
    r"(?:(?:为什么|怎么)你?|你(?:为什么|怎么)?)?(?:就|难道|现在|一直|都|从来都?)?"
    r"(?:会不会|能不能|可不可以|可以|会|能|不会|不能|不可以|不|有没有|没有|支持|是不是不会|是不是不能)"
    rf"(?:{_CONTACT})(?:的能力|这个功能)?"
    r"|(?:你)?(?:是不是|难道)?只能等我(?:来)?(?:找你|联系你|先开口)"
    r"|(?:你(?:的)?)?主动(?:联系|消息)(?:功能)?(?:开了|开启了|打开了|关了|关闭了|开着|启用了)"
    r")(?:吗|嘛|么|呢|呀|啊|吧)?"
)


def _contact_phrase(text):
    return unicodedata.normalize("NFKC", text).translate(_CONTACT_CHARS).strip().lower()


def asks_about_contact(text):
    words = _contact_phrase(text)
    phrase = words.rstrip("。?!").strip()
    if "不" in phrase and "?" not in words and not re.search(r"为什么|怎么|是不是|能不能|会不会|可不可以|[吗嘛么呢]$", phrase):
        return False
    return _CONTACT_QUESTION.fullmatch(phrase) is not None


def mentions_contact(text):
    words = _contact_phrase(text)
    return bool(re.search(rf"你(?:现在|以后|怎么|为什么)?(?:能|会|可以|不会|不能|不)?(?:{_CONTACT})"
                          r"|你(?:是不是)?只能等我|主动(?:联系|消息)(?:功能|设置|开关)", words))


def contact_answer(prefs, pause, worker_ready):
    if pause == "disabled":
        return ("我可以在聊天里主动给你留言。现在主动联系已关闭，想开启的话，可以在网页版「Fairy 的家」"
                "的「求助与安静时段」勾选「允许 Fairy 主动发消息」，再保存联系设置。")
    limits = f"每天最多 {prefs['daily_limit']} 次，每周最多 {prefs['weekly_limit']} 次。"
    start, end = prefs["quiet_start"], prefs["quiet_end"]
    quiet = f"北京时间 {start} 到 {end} 是安静时段。" if start != end else ""
    if pause == "snoozed":
        return "主动联系已开启，今天已暂停。我会等暂停结束，再看有没有合适的事来找你。"
    if pause == "quiet":
        return f"主动联系已开启。现在是安静时段，北京时间 {end} 之前我会保持安静。"
    if pause in ("daily", "weekly"):
        period = "今天" if pause == "daily" else "本周"
        return f"主动联系已开启，{period}已经达到发送上限了。{limits}"
    if not worker_ready:
        return f"主动联系已开启，但我现在无法确认后台正常运行，可能发不出新消息。{quiet}{limits}"
    example = "跟进我们没聊完的事，或是" if prefs["reflection_enabled"] else ""
    return (f"我可以主动来找你呀。比如{example}在纪念日给你留句话。"
            f"主动联系已开启，有合适的事我才会在聊天里发消息。锁屏提醒还需要单独配置。{quiet}{limits}")


def asking_for_overview(text):
    text = unicodedata.normalize("NFKC", text).strip().rstrip("。?!！").strip()
    return OVERVIEW.fullmatch(text.removesuffix("呢").removesuffix("啊")) is not None


def checks_call_audio(text):
    phrase = unicodedata.normalize("NFKC", text).strip().rstrip("。?!").strip()
    return re.fullmatch(
        r"(?:fairy[,、，\s]*)?(?:你)?(?:能)?[听聽]得?(?:[见見]|到)"
        r"(?:我(?:[说說][话話]|的[声聲]音)?)?(?:[吗嗎嘛么麼不])", phrase, re.IGNORECASE,
    ) is not None


def describes_tools(text):
    return (any(q in text for q in ("能不能", "你能", "你会", "你可以", "你支持", "可以帮我"))
            and any(word in text for word in ("语音", "视频", "摄像头", "提醒", "表格", "文件", "文档", "联网", "搜索")))


def feature_inquiry(text):
    if asks_about_contact(text):
        return "initiative"
    phrase = unicodedata.normalize("NFKC", text).strip().lower().rstrip("。?!！").strip()
    if re.fullmatch(r"(?:fairy[,， ]*)?(?:请问)?(?:你)?(?:现在)?(?:会不会|能不能|可以|会|能)(?:唱歌|唱首歌|唱一首歌)(?:给我听)?(?:吗|嘛|么|呢|呀|啊)?|(?:请|给我)?唱(?:一)?首歌(?:给我听)?(?:吧|好吗)?", phrase):
        return "singing"
    call = re.fullmatch(r"(?:fairy[,， ]*)?(?:请问)?(?:你|fairy)?(?:现在)?(?:能不能|可不可以|可以|能|会|支持|有没有|有)"
                        r"(?:和我|跟我|帮我|给我)?(?:打|进行|使用|开)?(视频通话|语音通话|视频聊天|语音聊天|视频|语音)"
                        r"(?:功能)?(?:吗|么|呢)?", phrase)
    if call:
        return "video_call" if "视频" in call[1] else "voice_call" if call[1] in ("语音通话", "语音聊天") else "voice"
    match = re.fullmatch(r"(?:fairy[,， ]*)?(?:请问)?你(?:现在)?(?:能|会|可以|支持)"
                         r"(?:查看|解析|分析|读取|读懂|处理)(?:哪些|什么)?\s*"
                         r"(?:excel\s*)?(?:文件|表格|文档|电子表格)(?:文件)?(?:吗|么|呢)?", phrase)
    return "documents" if match else None


def available_actions(*, owner, voice, search, reviewed_memory, voice_call=False, video_call=False, study=False):
    actions = {}
    if owner:
        actions["documents"] = "发来表格或文档，然后在这个话题里追问。比如发一张 Excel 表，再问「帮我分析这个文档」。"
        actions["reminders"] = "告诉我提醒的时间和事项，比如「明天下午三点提醒我喝水」。时间有歧义时，我会先和你确认。"
        if voice:
            actions["voice"] = "想听我的声音，可以说「给我发条语音」，也可以给我发语音消息，我会用语音回你。"
        if voice_call:
            actions["voice_call"] = "想直接聊，点聊天框旁的「＋」→「语音通话」，听到回复后可以接着说。"
        if video_call:
            actions["video_call"] = "点「＋」→「视频通话」打开摄像头，再问我眼前的东西，或点「看看当前画面」。"
        if study:
            actions["learning"] = "想让我研究一个主题，可以说「你去学一下钢琴和弦」。我会把它加入后台学习队列。"
    if search:
        actions["search"] = "要查公开资料或天气，可以直接说「联网查上海今天的天气」。"
    if reviewed_memory:
        actions["memory"] = "想让我记住一项偏好，可以说「请记住……」。你确认记忆提案后，它才会写入长期记忆。"
    actions["history"] = "要接着聊以前的话题，可以从「历史」打开那段对话。"
    return actions


def singing_answer(voice_available):
    if voice_available:
        return "我还不会唱歌，不过可以发语音消息。你说「给我发条语音」，就能听到我的声音。"
    return "我现在还不能唱歌，后台的语音合成也暂时没就绪。我们可以先聊聊你想了解的歌曲或唱法。"
