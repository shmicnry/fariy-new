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
_REACH_ME = r"(?:来?找我|联系我|给我发消息)"
_WHY = r"(?:为什么|为啥|怎么)"
_VOLUNTARY = r"是(?:你|fairy)?(?:自己决定|自愿|发自内心)的"
_PERIOD = r"(?:每天|每周|一天|一周)"
_QUIET_QUESTION = re.compile(
    r"(?:fairy[,、]*)?(?:请问)?(?:"
    r"(?:这个|你的?)?安静时段(?:是几点|是什么|是固定的吗|怎么设置的|有什么用|的设定是因为啥|为什么要设置|怎么决定的)"
    r"|(?:为什么|为啥)(?:要|有|设置|设|要设置|要设)安静时段"
    r"|(?:你的?)?安静时段(?:是?为啥|是?为什么|是?干嘛的|为什么是固定的|能不能调整|可以调整)"
    r"|(?:我熬夜时|我还没睡时|我熬夜的时候|晚上|半夜|夜里|深夜)你(?:还)?(?:会|能|会不会|能不能)主动(?:找我|联系我|给我发消息)"
    r")(?:吗|呢|呀|啊)?"
)
_CONTACT_TIMING = re.compile(
    r"(?:fairy[,、]*)?(?:请问)?(?:"
    # Keep a concrete contact subject even for questions about willingness.
    rf"(?:{_WHY}你?|你{_WHY}?)?(?:主动{_REACH_ME}|主动联系|主动消息)的?"
    rf"(?:(?:次数|时间|频率)?{_WHY}?(?:是不是|还)?(?:有(?:没有)?|受)(?:次数|时间|频率)?(?:限制|上限)"
    rf"(?:呢?,{_VOLUNTARY})?"
    r"|(?:次数上限|次数|频率|上限|间隔|模式)是?(?:多少|什么|多久|怎么决定的)"
    rf"|{_VOLUNTARY})"
    # Counts are questions only with an interrogative. Leave instructions alone.
    rf"|你?{_PERIOD}?(?:最多)?(?:会|能|可以)?主动(?:{_REACH_ME}(?:几|多少)次|给我发(?:几|多少)条消息)"
    rf"|(?:{_WHY}你?|你{_WHY}){_PERIOD}(?:最多)?(?:只能|能|可以)?主动{_REACH_ME}[零一二两三四五六七八九十0-9]+次"
    rf"|你多久(?:会|能|可以)?主动{_REACH_ME}(?:一次)?"
    rf"|你(?:能|会|可以|能不能|会不会|可不可以|(?=.+[吗嘛么呢]$))自己决定(?:什么时候|何时|要不要)(?:主动)?{_REACH_ME}"
    rf"|你(?:能|会|可以)按(?:照)?自己的(?:想法|意愿)主动{_REACH_ME}"
    r")(?:吗|嘛|么|呢|呀|啊)?"
)


def _contact_phrase(text):
    return unicodedata.normalize("NFKC", text).translate(_CONTACT_CHARS).strip().lower()


def asks_about_contact(text):
    words = _contact_phrase(text)
    phrase = words.rstrip("。?!").strip()
    if _QUIET_QUESTION.fullmatch("".join(phrase.split())):
        return True
    if "不" in phrase and "?" not in words and not re.search(r"为什么|怎么|是不是|能不能|会不会|可不可以|[吗嘛么呢]$", phrase):
        return False
    return bool(_CONTACT_QUESTION.fullmatch(phrase) or _CONTACT_TIMING.fullmatch("".join(phrase.split())))


def mentions_contact(text):
    words = _contact_phrase(text)
    if any(_CONTACT_TIMING.fullmatch(part) for part in re.split(r"[,。?!;]", "".join(words.split()))):
        return True
    return bool(re.search(rf"你(?:现在|以后|怎么|为什么)?(?:能|会|可以|不会|不能|不)?(?:{_CONTACT})"
                          r"|你(?:是不是)?只能等我|主动(?:联系|消息)(?:功能|设置|开关)", words))


def contact_answer(prefs, pause, worker_ready):
    if pause == "disabled" or not prefs.get("enabled", True):
        return ("我可以在聊天里主动给你留言。现在主动联系已关闭，想开启的话，可以在网页版「Fairy 的家」"
                "的「求助与安静时段」勾选「允许 Fairy 主动发消息」，再保存联系设置。")
    if prefs["daily_limit"] == 0 or prefs["weekly_limit"] == 0:
        return "主动联系开关已开启，但每日或每周上限设为了 0。两种模式下我都不会主动发消息。"

    if prefs.get("contact_mode") == "adaptive":
        rules = ("按当前设置，我会根据近期互动调整联系间隔，判断何时来找你，没有固定的每日或每周次数。"
                 "你未回复时，我不会连发普通话题。同一条分享也不会重复发。")
    else:
        rules = ("我会按当前设置选择联系时机。为了减少打扰，主动联系有固定上限，"
                 f"每天最多 {prefs['daily_limit']} 次，每周最多 {prefs['weekly_limit']} 次。")
        if prefs.get("share_experiences"):
            rules += "自主活动分享每天最多一次，计入联系上限。"

    start, end = prefs["quiet_start"], prefs["quiet_end"]
    mode = prefs.get("quiet_mode", "fixed")
    quiet = ""
    quiet_now = f"现在是安静时段，北京时间 {end} 之前我会保持安静。"
    if mode == "off":
        quiet = "目前没有设置定时静默。"
    elif start == end:
        quiet = ""
    elif mode == "adaptive":
        quiet_now = "现在我会先保持安静。"
        quiet = (f"怕打扰你休息，我会跟随你的作息，北京时间 {start} 到 {end} 只是参考。"
                 "夜里连续聊天，或你说「我还醒着」，我可以暂时在聊天里留言。"
                 "你说「晚安」或停聊一阵后，我会安静下来。你设的提醒仍会按时处理。")
    elif pause != "quiet":
        quiet = f"北京时间 {start} 到 {end} 是安静时段。"
    status = {
        "snoozed": "今天已暂停。",
        "quiet": quiet_now,
        "resting": "你刚才说要休息，我会先不打扰。醒了可以告诉我「我醒了」。",
        "daily": "今天已经达到发送上限了。",
        "weekly": "本周已经达到发送上限了。",
        "busy": "你说过在忙或想安静一会儿，我先不打扰。忙完可以告诉我「我有空了」。",
        "cooldown": "离上次主动留言还不够久，我会再等等。",
        "unanswered": "我在等你回复上条主动消息。",
    }.get(pause, "")
    if not worker_ready:
        status += "我现在无法确认后台正常运行，可能发不出新消息。"
    if not status:
        example = "跟进我们没聊完的事，或是" if prefs["reflection_enabled"] else ""
        status = f"我可以在聊天里主动给你留言，比如{example}在纪念日给你留句话。锁屏提醒还需要单独配置。"
    return f"主动联系已开启。{status}{rules}{quiet}"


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


def asks_about_singing_study(text):
    phrase = unicodedata.normalize("NFKC", text).strip().lower().rstrip("。?!").strip()
    return re.fullmatch(
        r"(?:fairy[, ]*)?(?:请问|那[, ]*)?你(?:现在|自己|也)?(?:可以|可不可以|能不能|能|会不会|会)"
        r"(?:自己|去|试着)?(?:学习|学会|学)(?:一下|一学)?(?:怎么|如何)?唱歌(?:的技巧|的知识)?"
        r"(?:吗|嘛|么|呢|呀|啊)?", phrase,
    ) is not None


# Whole questions only. A subject, document title or query after a tool name
# belongs to the action parser, not to the capability overview.
_TOOL_QUESTION = re.compile(
    r"(?:fairy[, ]*)?(?:请问)?你?(?:现在|还|是不是)?"
    r"(?:支持|能不能|可以|可不可以|能|会不会|会|不会|不能|没有|有没有|有)"
    r"(?:"
    r"(?P<briefings>(?:每天|每日|定时)?(?:给我|帮我)?"
    r"(?:(?:订阅|推送|发送?|整理)?(?:一份)?(?:(?:每日|每天)的?)?(?:新闻简报|新闻订阅|简报|早报|晨报)"
    r"|(?:订阅|推送|发送?)新闻))"
    r"|(?P<search>(?:联网|上网|网络|网页)(?:搜索|查询|搜资料|查资料|查天气)?)"
    r"|(?P<knowledge>(?:帮我)?(?:查询?|搜(?:索)?|检索|调研|访问)?(?:我的)?"
    r"(?:(?:生活|工作|研究)(?:空间)?的?)?知识库(?:检索|搜索|查询|调研)?)"
    r"|(?P<cards>(?:帮我)?(?:自动|自主|自己)?(?:做|制作|设计|生成|优化|调整)(?:一?张)?卡片)"
    r"|(?P<desktop>(?:帮我|替我)?(?:控制|操作|操控|使用|协助操作)(?:我的|你的|后台的?|后端的?)?\s*"
    r"(?:mac(?:\s*mini)?|电脑|计算机)(?:桌面|应用|软件)?\s*)"
    r"|(?P<learning>(?:自主|主动|自动|自己)学习)"
    r"|(?P<memory>(?:长期)?记忆)"
    r")(?:的?(?:功能|能力))?[吗么嘛呢呀]?"
)


def feature_inquiry(text):
    if asks_about_contact(text):
        return "initiative"
    phrase = unicodedata.normalize("NFKC", text).strip().lower().rstrip("。?!！").strip()
    if question := _TOOL_QUESTION.fullmatch(phrase):
        return question.lastgroup
    if re.fullmatch(r"(?:每日简报|新闻简报|早报|晨报)(?:怎么|如何)(?:设置|订阅|开通|使用)", phrase):
        return "briefings"
    cards = r"(?:便笺|便签|备忘录|笔记|纪念日|生日(?:提醒)?|事项确认|待确认事项|确认卡)(?:卡片?)?"
    if re.fullmatch(
        rf"(?:请问)?(?:你)?(?:现在|还)?(?:支持|有|能|可以|会不会|会|能不能|可不可以|有没有)"
        rf"(?:帮我|给我)?(?:设置|创建|添加|发|保存|记下|记录|记)?(?:一?[个条张])?"
        rf"(?:{cards}|(?:哪些|什么|几种)?卡片)(?:的?功能)?(?:吗|呢|呀|啊)?"
        rf"|(?:{cards}|卡片)(?:怎么用|怎么设置|怎么创建|怎么记|有什么用)|卡片有哪些", phrase,
    ):
        return "cards"
    if re.fullmatch(
        r"(?:请问)?(?:你)?(?:现在|还|明明|是不是|不是(?:说你?)?|(?:怎么|为什么|为啥)(?:又|还)?(?:说你?)?)?"
        r"(?:有没有|会不会|能不能|可不可以|可以|会|能|支持|有|不会|不能|没有)"
        r"(?:帮我|给我)?(?:设置?|创建|建|添加|记录)?(?:一?[个条张项])?(?:到点|定时)?"
        r"(?:主动)?(?:给我)?(?:发消息)?"
        r"(?:提醒我?|待办(?:事项|卡片)?|闹钟|叫醒我|喊醒我|[叫喊]我(?:起床|起来))"
        r"(?:的?(?:功能|能力))?(?:了)?(?:吗|嘛|么|呢|呀|啊)?|(?:待办(?:事项|卡片)?|定时提醒)(?:怎么用|怎么设置|怎么创建)", phrase,
    ):
        return "reminders"
    if asks_about_singing_study(text):
        return "singing_study"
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
        actions["research"] = ("试试「科技简报」「调研工作知识库：项目预算；交付时间」或「重新执行上次调研」。"
                               "发送「分析K线」可查看日线格式，发「本机能跑什么模型」可检查后端选模配置。")
        actions["documents"] = "发来表格或文档，然后在这个话题里追问。比如发一张 Excel 表，再问「帮我分析这个文档」。"
        actions["reminders"] = ("我可以设置定时提醒，到点在聊天里发卡片，也能记待办。比如「明天七点叫我起床」或"
                                "「记个待办，明天下午三点提醒我交报告」。你可以在卡片上确认完成或稍后提醒。"
                                "一次也能记多件事，比如「待办：明早九点交报告、取快递」。同一时间会合并提醒，看到清单后可以说「第二件完成了」。"
                                "系统闹钟是否设好，请看手机上的提示。")
        actions["cards"] = ("我支持便笺、待办、提醒、纪念日和事项确认。可以说「记个便笺，充电器在书桌上」"
                            "或「帮我记一下妈妈的生日，5月20日」。事项确认只支持你同意后保存笔记，"
                            "比如「等我确认后再保存笔记，带上纸质资料」。"
                            "也可以发「做一张卡片：周末出行」并换行写内容，生成展示卡片。"
                            "说「卡片精简一点」或「撤销卡片样式」能调整后续同类卡片。")
        if voice:
            actions["voice"] = ("你发文字、语音都可以，我会看内容选择怎么回。"
                                "想听我的声音，可以说「给我发条语音」。只想看文字，也可以直接告诉我。")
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


def singing_answer(voice_available, *, study=False, learning_question=False):
    learning = ("我可以从本机资料里学习唱歌的知识，比如节奏和音准的练习方法。"
                "想让我开始，就说「你去学一下唱歌」。" if study else
                "后台的学习与反思已关闭。我们可以先聊聊唱歌技巧。")
    if learning_question:
        voice = "我现在的语音只能朗读，" if voice_available else "语音合成暂时不可用，我也"
        return learning + voice + "还不能按旋律演唱。"
    if voice_available:
        return "我还不能按旋律唱歌。你说「给我发条语音」，就能听到我的声音。" + learning
    return "我还不能按旋律唱歌，语音合成也暂时不可用。" + learning
