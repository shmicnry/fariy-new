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
