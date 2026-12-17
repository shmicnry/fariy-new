"""Audit untrusted model replies independently of the command router."""
import re
import unicodedata

from . import expression as feedback_text

_DOMAINS = (
    ("briefings", re.compile(r"简报|早报|晨报|(?:每天|每日|天天).{0,16}(?:新闻|要闻|资讯)|新闻(?:订阅|摘要|推送)|定时推送|订阅.{0,6}新闻")),
    ("reminders", re.compile(r"提醒|闹钟|待办|到[时点].{0,6}(?:喊|叫|通知)|叫醒|叫你起床")),
    ("cards", re.compile(r"便笺|便签|备忘录|纪念日|生日卡|确认卡")),
    ("initiative", re.compile(r"主动(?:给你|联系|找你|发)|定时(?:发送|发消息)|每天.{0,6}发消息")),
    ("documents", re.compile(r"分析(?:文件|文档|表格)|读取(?:文件|文档)|阅读文档")),
    ("knowledge", re.compile("知识库")),
    ("desktop", re.compile(r"(?:操作|控制|接管|暂停|打开|点击|核对).{0,9}mac(?![a-z])|"
                           r"(?<![a-z])mac(?:\s*mini)?.{0,10}(?:桌面|接管|操作|打开|点击|核对)", re.I)),
    ("search", re.compile(r"联网(?:查|搜)?|搜索网页|网上搜索")),
    ("location", re.compile(r"手机定位|定位(?:权限|功能|能力|服务|到|你|我|过)|(?:获取|读取|查询|共享|查看|访问|支持|使用|查到|拿到).{0,9}(?:定位|位置|经纬度)|精确位置|当前位置")),
    ("weather", re.compile(r"天气|气温|天气预报")),
    ("video_call", re.compile("视频通话")),
    ("voice_call", re.compile("语音通话")),
    ("voice", re.compile(r"语音(?:回复|朗读)|朗读文字")),
    ("learning", re.compile("自主学习|后台学习")),
    ("memory", re.compile("长期记忆|记忆功能")),
    ("history", re.compile("聊天记录|历史会话")),
    ("research", re.compile("分析K线|日线分析|分题调研")),
)
_DEVICE_CLAIM = re.compile(
    r"(?:我|手机|你)(?:已经|已|刚才|刚|刚刚|成功|刚才已经|刚刚已经).{0,9}(?:获取|拿到|定位到|读取|查到|查过|查了|测到|查询了|授权|允许)"
    r"|(?:手机)?定位(?:权限)?(?:已开启|已关闭|已允许|被拒绝|已授予|成功了)"
    r"|(?:我|你)(?:已|已经|现在|目前)?(?:没有|有|获得了|开启了|关闭了|授予了|给了我)(?:手机|精确)?定位权限"
    r"|(?:我会|我可以|我能).{0,10}(?:后台|自动|实时|持续).{0,8}(?:定位|跟踪你|获取你的位置)"
)
_DENY = re.compile(
    r"我(?:现在|目前|还|暂时|本身|也)?(?:没有|没法|无法|不能|不支持|没办法|不具备|不会|做不到)"
    r"|(?:不具备|不支持|没有).{0,16}(?:能力|功能)|(?:没有|不支持)定时推送"
)
_CONDITIONAL = re.compile(r"如果|假如|若|要是|假设|的话")
_ASKS = re.compile(r"(?:fairy,?)?(?:请问,?)?你?(?:现在|目前|还)?(?:能|会|可|支持|有|不能|帮我|替我|给我)", re.I)
_REFERENCE = re.compile(
    r"(?:([^,?。!;]{1,36})[,?。!;])??(?:(?:不过|但是|但|抱歉),?)?"
    r"(?:这个|这[个项种]?(?:功能|能力))[,、]?我(?:暂时|目前|现在|还)?(?:没有|不具备|不支持|做不到|办不到)"
)
_MAC_CLAIM = re.compile(r"(?:已(?:经)?|我刚|我帮你|我替你).{0,14}(?:打开|启动|点击|按下|切到|核对|接管|解除接管|暂停操作)"
                        r"|(?:打开|启动|点击|接管|解除接管).{0,16}(?:成功|完成)")
_CLAIM = re.compile(
    r"(?:我|已经|已为你|已帮你|已给你|帮你|给你).{0,12}(?:设置|订阅|创建|取消|安排|建好|记好|记到|保存|改到|改为|开通|加到|添加).{0,14}(?:了|好|成功|完成)"
    r"|已(?:经)?(?:为你|替你|给你|帮你)?(?:设置|设好|订好|建好|订阅|创建|安排|添加|取消|保存|记录|修改|开通|推送|开启|关闭|提醒)"
    r"|(?:提醒|订阅|闹钟|待办|简报|便笺|便签).{0,8}(?:已|设好|建好|记好|订好|取消了|成功)"
    r"|(?:我会|我将|明天我|到时|到点|届时).{0,28}(?:提醒你|通知你|叫你|发给你|给你发|推送|发送|送到|叫醒你|联系你)"
)
_TIMED_PROMISE = re.compile(
    r"(?:^|[, ])(?:明天|明早|明晚|今天|每天|每日|后天|\d{1,2}:\d{2})[^,?。]{0,15}?"
    r"准时(?:提醒你|通知你|叫你|给你发|发送|推送)"
)
_QUOTING = re.compile(r"翻译|改写|润色|解释这句|这句话|举个例子|写一段|写个故事|模拟对话|扮演")
_EXAMPLE = re.compile(r"「[^」]*」|“[^”]*”|‘[^’]*’|《[^》]*》|\"[^\"]*\"")
_OPT_OUT = re.compile(r"(?:不要|不用|不必|无需|不需要|别)(?:再|给我|帮我|你)?(?:提醒|叫醒|通知|设置提醒|发简报|推送|定位|获取.{0,5}位置)")
_NEGATIVE = re.compile(r"不要|不用|不必|无需|不需要|别再|别帮|如果|假如|他说|她说|转述|[?？]|[吗么呢]$")
_UNCERTAIN = re.compile(r"还没|尚未|未能|未设置|未开启|未订阅|没设置|请确认|请告诉|需要确认|想让我|几点|[?？]")
_LIMITATION = re.compile(r"(?:不|无法)(?:能|会)?保证|权限|未授权|锁屏|手机系统|第三方|(?:这次|本轮|目前).{0,4}没有(?:给你|为你|帮你)?(?:设置|创建|订阅|修改|取消)|没有(?:收到|看到|找到|开启|启用|打开|关闭)")
_REQUEST = re.compile(r"(?:请|麻烦|帮我|替我|给我|为我).{0,24}(?:提醒|闹钟|待办|便笺|便签|订阅|简报|早报|通知我)"
                      r"|(?:每天|每日|天天|每早|每晚).{0,35}(?:新闻|简报|晨报|早报|资讯|要闻)"
                      r"|(?:提醒我|到点叫我|通知我|叫醒我)")
_PAUSE_PREVIEW = re.compile(r"我(?:还|本身|现在|目前|也|暂时)?(?:不|没|已|会|将|无法|帮你|做不到)|已经|已为|已设|已订|已帮|已给|到点|到时|届时")


def domains(words):
    return [feature for feature, pattern in _DOMAINS if pattern.search(words)]


def domain(words):
    for feature, pattern in _DOMAINS:
        if pattern.search(words):
            return feature


def needs_check(words):
    # Ordinary discussion of read-only subjects can still use filtered previews.
    # Hold the entire response for actions, device data and explicit ability checks.
    return bool(_REQUEST.search(words) or any(key in (
        "briefings", "reminders", "cards", "initiative", "desktop", "location", "weather",
    ) for key in domains(words)))


def tentative(reply):
    return bool(_PAUSE_PREVIEW.search(reply) or domain(reply))


def mismatched(words):
    return bool(domain(words) and not _QUOTING.search(words)
                and re.search(r"你(?:又)?(?:理解错|搞错|弄错|听错|误会)|我说的不是|我的意思不是", words))


def aligned(words, start, end, next_start, when, title, single):
    """Require an exact clock boundary and its own task in the same clause."""
    if not when or not title or words[max(0, end - len(when)):end] != when:
        return False
    return when.endswith(words[start:end].strip()) and title in (words if single else words[end:next_start])


def _inherited_denial(question, body):
    # Only a reply to one directly addressed capability can omit its subject.
    reply = re.sub(r"\s+", "", body).rstrip("。!")
    if _LIMITATION.search(reply) or _CONDITIONAL.search(question):
        return
    if match := _REFERENCE.fullmatch(reply):
        subject = match[1]
        if subject and not (domain(subject) and (subject in question or subject.startswith(("我支持", "我可以", "我能")))):
            return
    elif not re.fullmatch(
            r"(?:抱歉,|对不起,)?我?(?:做不到|办不到|无法做到|没这个功能|没有这个能力|不会|不支持)"
            r"(?:,我(?:没这个功能|没有这个能力|做不到))?", reply):
        return
    candidates = set(domains(question) + domains(reply))
    if len(candidates) == 1:
        return candidates.pop()


def classify(words, reply):
    """The reply itself can reveal a false denial even on a completely novel request."""
    if not reply or _QUOTING.search(words):
        return
    body = unicodedata.normalize("NFKC", reply)
    desktop_request = domain(words) == "desktop"
    opted_out = _OPT_OUT.search(words)
    question = re.sub(r"\s+", "", unicodedata.normalize("NFKC", words))
    directed = _ASKS.match(question) or any(p.match(question) for _, p in _DOMAINS)
    for sentence in re.split(r"[。!;\n]", body):
        # "已经设好了，明天的提醒" names the action in a separate clause.
        # Don't let a trailing question hide a claim or a quotation become one.
        topic = domain(sentence) or ("desktop" if desktop_request else None)
        if not topic:
            continue
        for clause in _EXAMPLE.sub("", sentence).split(","):
            feature = domain(clause)
            if (feature or topic) in ("location", "weather") and _DEVICE_CLAIM.search(clause):
                return "unsupported_claim", feature or topic
            if ((feature or topic) == "desktop" and _MAC_CLAIM.search(clause)
                    and not _UNCERTAIN.search(clause)):
                return "unsupported_claim", "desktop"
            if (feature and not opted_out and not _NEGATIVE.search(clause) and not _LIMITATION.search(clause)
                    and not _CONDITIONAL.search(clause) and (denial := _DENY.search(clause))
                    and (denial[0].startswith("我") or directed and denial.start() == 0)):
                return "denial", feature
            if ((feature or topic) in ("reminders", "briefings", "cards", "initiative")
                    and (_CLAIM.search(clause) or _TIMED_PROMISE.search(clause))
                    and not _UNCERTAIN.search(clause)):
                return "unsupported_claim", feature or topic
    if directed and not opted_out and (feature := _inherited_denial(question, body)):
        return "denial", feature
    if mismatched(words):
        return "misunderstood", domain(words)
    if (not opted_out and _REQUEST.search(words) and not _NEGATIVE.search(words)
            and not _UNCERTAIN.search(body) and not _LIMITATION.search(body)):
        feature = domain(words)
        if not feature and re.search("新闻|资讯|要闻", words):
            feature = "briefings"
        if feature in ("briefings", "reminders", "cards"):
            return "unhandled", feature


def correction(feature, capabilities):
    if feature == "location":
        return capabilities.get(feature, "我支持通过 iPhone 按需定位。") + "本次没有读取位置或确认新的授权。"
    if feature == "weather":
        return capabilities.get(feature, "我支持按城市查询天气。") + "这次还没有取得天气预报。"
    if feature == "desktop":
        state = capabilities.get(feature, "我可以按授权操作后端 Mac。")
        return state + "本轮没有执行桌面操作。发「Mac 操作进度」可以核对状态。"
    if feature == "reminders":
        return "我可以在聊天里设置提醒和待办。" + feedback_text.SCHEDULE.say()
    if feature == "briefings":
        return capabilities.get("briefings") or "我支持每日简报。这次未设置或修改订阅，请告诉我主题和北京时间。"
    if feature == "cards":
        return "我支持便笺、待办和纪念日。这次还没保存或更改卡片，请确认要记录的内容。"
    if feature == "initiative":
        return capabilities.get(feature, "我可以按设置主动联系你。") + "这次还没有安排新的任务。"
    return capabilities.get(feature) or "我还没核实这项服务的当前配置，本次没有执行操作。"
