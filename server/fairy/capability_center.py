"""Live capability descriptions for the owner. Reading them never grants permission."""
from subprocess import SubprocessError
from typing import NamedTuple

from sqlalchemy import select

from . import chat_capabilities, desktop_control, home, home_spaces, initiative, outlook, world_news
from .store import Record
from .device_location import LOCATION, WEATHER


_LABELS = {
    "cards": "卡片排版、便笺、纪念日和事项确认", "reminders": "定时提醒和待办",
    "documents": "文档与表格分析", "research": "日线分析",
    "memory": "经确认保存记忆", "learning": "后台学习", "history": "历史会话",
    "voice": "语音朗读", "voice_call": "语音通话", "video_call": "视频通话",
    "search": "联网查询", "location": "手机定位", "weather": "城市天气",
    "briefings": "每日简报", "knowledge": "知识库", "initiative": "主动联系", "desktop": "Mac 桌面协作",
}

_UNAVAILABLE = {
    "voice": "语音合成暂时不可用，请检查后端的本地语音合成配置。",
    "voice_call": "语音通话暂时不可用，请检查后端的本地语音识别和合成配置。",
    "video_call": "视频通话暂时不可用，请检查后端的视频通话或本地语音配置。",
    "search": "公开网页搜索服务未配置。请检查后端的联网搜索设置。",
    "learning": "后台学习与反思已关闭。开启后，你可以告诉我想学的公开主题。",
    "memory": "记忆提案已关闭。你可以在模型设置中检查记忆模式。",
}


class Status(NamedTuple):
    available: bool
    detail: str


class Snapshot(dict):
    """Owner-facing answers and a separate projection without personal settings."""
    def __init__(self, actions, status: dict[str, Status]):
        super().__init__(actions)
        self.status = status
        self.local = {}
        self.checks = {}


def news_block(s, data, *, contact_enabled=None):
    """Report the actual subscription prerequisites, independent of delivery timing."""
    if contact_enabled is None:
        contact_enabled = initiative._prefs(s)["enabled"]
    if not contact_enabled:
        return "主动联系未开启。请在「Fairy 的家」检查联系设置。"
    if not data.get("news_enabled"):
        return "公开新闻阅读未开启。可在「成长与进化」开启新闻阅读。"
    prefs = home.preferences(s)[0]
    if reason := outlook._paused(s, prefs):
        return reason
    if not outlook._news_allowed(s, prefs, data):
        return "阅读活动或生活空间的导入、学习、搜索权限未开启。"
    if not world_news.available(outlook._hosts(s)):
        return "当前没有获准的公开新闻来源。"
    return ""


def _delivery(prefs, pause):
    if not prefs["enabled"]:
        return "主动联系未开启。"
    if not prefs["daily_limit"] or not prefs["weekly_limit"]:
        return "主动联系上限为零，暂停投递。"
    if pause:
        return "主动联系已开启，当前暂停投递。"
    return "主动联系已开启，发送受静默和频率限制。"


def _knowledge(s):
    if not home.host_active(s):
        return Status(False, "当前机器未启用居家活动，暂时无法在聊天中查知识库。")
    spaces = [label for key, label in (("life", "生活"), ("work", "工作"), ("research", "研究"))
              if home_spaces.policy(s, key)["chat_search"]]
    state = ("当前可以查询" + "、".join(spaces) + "空间的知识库，每次查一个空间。"
             if spaces else "目前没有向聊天开放的知识库。")
    return Status(bool(spaces), state + "可以在「空间设置」里核对检索和聊天查询授权。")


def _desktop(s):
    if desktop_control.state(s)[0]:
        return Status(False, "你已接管 Mac，桌面操作已暂停。")
    prefs, _ = home.preferences(s)
    if not prefs.desktop_enabled or not home.host_active(s):
        return Status(False, "可在「Fairy 的家」开启 Mac 桌面操作和应用授权。")
    enabled = s.scalar(select(initiative.DATA["mac_execute"].as_boolean()).where(
        Record.scope == "owner", Record.kind == "config", Record.status == "active",
    ))
    if not enabled:
        return Status(False, "Mac 执行开关未开启，暂时不能操作应用。")
    if "desktop" in prefs.activities:
        return Status(True, "可按授权安排多步 Mac 操作、观察指定窗口。")
    if {"douyin", "game"}.intersection(prefs.activities):
        return Status(True, "可按授权观察指定 Mac 窗口。其他应用操作需单独授权。")
    return Status(True, "已开启 Mac 桌面，仅可执行已授权的居家活动。")


def check_desktop(actions, probe):
    """Check host permissions without taking a screenshot, bringing an app forward or asking for access."""
    if not actions.status["desktop"].available:
        return
    try:
        flags = probe()
    except (OSError, ValueError, SubprocessError, TimeoutError):
        flags = {}
    checks = []
    blockers = []
    for key, label in (("accessibility_permission", "辅助功能"), ("screen_recording_permission", "录屏")):
        value = flags.get(key)
        state = "已允许" if value is True else "未允许" if value is False else "未能核实"
        checks.append(label + state)
        if value is not True:
            blockers.append(checks[-1])
    if not all(flags.get(key) is True for key in ("desktop_live", "desktop_guard", "desktop_vision")):
        blockers.append("桌面桥接尚未就绪")
    actions.checks["desktop"] = checks
    if blockers:
        detail = "、".join(blockers) + "。无法确认完整桌面协作可用，请在 Mac 检查。"
        actions.status["desktop"] = Status(False, detail)
        actions["desktop"] = detail


def snapshot(db, actions, *, worker_ready: bool) -> Snapshot:
    prefs, pause = initiative.contact_status(db)
    # Never load article text, subscriptions, topic names, or source credentials
    # for routine conversation. The permission check needs only this switch.
    with db.sessions() as s:
        enabled = s.scalar(select(initiative.DATA["news_enabled"].as_boolean()).where(
            Record.scope == outlook._SCOPE, Record.kind == outlook._KIND,
        ))
        try:
            reason = news_block(s, {"news_enabled": enabled}, contact_enabled=prefs["enabled"])
            knowledge = _knowledge(s)
            desktop = _desktop(s)
        except (OSError, ValueError, SubprocessError):
            reason = "无法核实本机居家权限，请检查「Fairy 的家」设置。"
            knowledge = Status(False, reason)
            desktop = Status(False, reason)
    contact = _delivery(prefs, pause)
    health = "" if worker_ready else "暂时无法确认后台运行正常，可能无法按时送达。"
    # The delivery capability is independent of whether there is a subscription.
    # A paused worker still accepts explicit reminders and authorized subscriptions.
    deliver = worker_ready and prefs["enabled"] and not pause
    brief = reason or ("可订阅每日简报。" + contact + "约定后两小时内空闲时发到原话题。新闻简报需有新报道，组合简报可单独发预报或新闻并标明缺项。")
    status = {
        "reminders": Status(True, "可建卡，到点由后台投递。手机锁屏提醒需单独设置。" + health),
        "initiative": Status(deliver, contact + health),
        "briefings": Status(deliver and not reason, brief + health),
        "knowledge": knowledge,
        "desktop": desktop,
    }
    result = Snapshot(actions, status)
    result.worker_ready = worker_ready
    result["location"] = LOCATION
    result["weather"] = WEATHER
    result["initiative"] = chat_capabilities.contact_answer(prefs, pause, worker_ready)
    result["knowledge"] = knowledge.detail
    result["desktop"] = desktop.detail + "聊天和通话中可说「我来接管 Mac」暂停操作。"
    result["reminders"] = actions["reminders"] + health if "reminders" in actions else status["reminders"].detail
    if "learning" in actions and not worker_ready:
        result["learning"] += "暂时无法确认后台正常运行，学习任务可能延后。"
    example = "" if reason else "例如「每天9点给我发新闻简报」。"
    result["briefings"] = ("每日简报按北京时间发送。" + status["briefings"].detail + example +
                           "发「查看每日简报」可查当前订阅。这次未设置或修改订阅。")
    return result


def answer(snapshot: Snapshot, feature: str) -> str:
    # Growth and voice services rely on key presence to mean "configured".
    # Keep missing keys absent while explaining the reason in direct replies.
    if feature in getattr(snapshot, "local", {}):
        return snapshot.get(feature, snapshot.local[feature][1])
    return snapshot.get(feature) or _UNAVAILABLE.get(feature, "我还没法确认这项能力的当前状态。")


def compact(snapshot: Snapshot) -> list[str]:
    """Describe supported features, never the owner's detailed settings or a receipt."""
    tools = "、".join(label for key, label in _LABELS.items() if key in snapshot and (key == "reminders" or key not in snapshot.status))
    states = snapshot.status
    return [
        f"Fairy 支持{tools}。",
        states["initiative"].detail,
        "每日简报按北京时间订阅。" + states["briefings"].detail,
        states["knowledge"].detail,
        states["desktop"].detail,
        ("视频通话打开镜头后可陪看，关镜头即停止共享。" if "video_call" in snapshot and "voice_call" in snapshot else "")
        + "外接摄像头需单独选定并在 Mac 确认，查书目须明确指定已配对设备。",
        "定位按次授权，查天气只需城市。简报仅用确认保存的城市，不能后台定位。",
        "未执行不等于没有能力。权限不足时说明条件，信息不全时追问，只有实际回执才能证明已执行。",
    ]


# Used by discovery, review, task planning and the read-only mind view. A link
# expresses a possible combination, never consent or a successful execution.
_RELATED = {
    "location": ("weather",), "weather": ("location", "briefings"),
    "briefings": ("weather", "cards", "initiative"), "reminders": ("cards",),
    "research": ("knowledge", "documents"), "desktop": ("cards",),
    "voice_call": ("voice", "location"), "video_call": ("voice_call", "location"),
    "memory": ("history",), "learning": ("knowledge",),
}


def directory(snapshot):
    rows = []
    for key, label in _LABELS.items():
        status = snapshot.status.get(key)
        if key == "location":
            state = "需核实"
        elif key not in snapshot:
            state = "暂不可用"
        elif status and not status.available:
            state = "暂不可用"
        elif key in ("voice_call", "video_call"):
            state = "服务就绪"
        elif key == "weather":
            state = "按城市查询"
        elif key == "desktop" and key not in getattr(snapshot, "checks", {}):
            state = "按应用授权"
        elif key in ("briefings", "initiative"):
            state = "已启用"
        else:
            state = "可用"
        rows.append(dict(key=key, label=label, state=state, detail=status.detail if status else answer(snapshot, key),
                         related=[_LABELS[dep] for dep in _RELATED.get(key, ())]))
    for key, (label, detail) in getattr(snapshot, "local", {}).items():
        rows.append(dict(key=key, label=label, state="可用" if key in snapshot else "暂不可用",
                         detail=detail, related=[]))
    return rows
