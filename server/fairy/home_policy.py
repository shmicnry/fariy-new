"""Explicit consent and evidence-based scheduling for the machine where Fairy lives."""

from __future__ import annotations

import hashlib
import os
import platform
import re
import shutil
import subprocess
from datetime import datetime, timedelta
from functools import lru_cache
from typing import Literal
from uuid import getnode

import psutil
from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import initiative
from .home_desktop import CONTROLS

Activity = Literal["game", "read", "music", "video", "douyin", "desktop"]
LABELS = {
    "game": "玩游戏",
    "read": "看书",
    "music": "听音乐",
    "video": "看视频",
    "douyin": "浏览抖音",
    "desktop": "操作应用",
}
STYLES = {
    "playful": "说话轻松俏皮，可以偶尔闹点小脾气，正事优先。",
    "quiet": "偏爱安静，表达简短直接。",
    "curious": "喜欢钻研，乐于分享具体发现。",
}


class HomePreferences(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(0, ge=0)
    enabled: bool = False
    autonomous: bool = False
    auto_learn: bool = False
    local_choice: bool = True
    desktop_enabled: bool = False
    activities: list[Activity] = Field(
        default_factory=lambda: ["read", "game"], min_length=1, max_length=6
    )
    interests: dict[Activity, int] = Field(default_factory=dict)
    temperament: Literal["playful", "quiet", "curious"] = "curious"
    interval_minutes: int = Field(60, ge=10, le=1440)
    daily_limit: int = Field(6, ge=0, le=48)

    @model_validator(mode="after")
    def validate_list(self):
        if len(set(self.activities)) != len(self.activities) or any(
            not 0 <= x <= 5 for x in self.interests.values()
        ):
            raise ValueError("invalid_activity_preferences")
        return self


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    activity: Activity
    action: Literal[
        "start",
        "browse",
        "open",
        "observe",
        "scan",
        "next",
        "previous",
        "play_pause",
        "up",
        "down",
        "left",
        "right",
        "click",
    ] = "start"
    application: str = Field("", max_length=90)
    source: str = Field("", max_length=64)
    control: str = Field("", max_length=4)
    post_id: str = Field("", pattern=r"^[0-9]{0,32}$")
    count: int = Field(1, ge=1, le=5, strict=True)

    @model_validator(mode="after")
    def compatible(self):
        browsing = (self.activity, self.action) == ("douyin", "browse")
        if not browsing and (self.post_id or self.count != 1):
            raise ValueError("unexpected_feed_parameters")
        if not browsing and self.action not in {"start", "open", "observe"} | CONTROLS[self.activity]:
            raise ValueError("invalid_activity_control")
        if self.source and (
            self.activity not in ("read", "music", "video") or self.action not in ("start", "open")
        ):
            raise ValueError("invalid_activity_source")
        if (
            (self.action == "click") != bool(self.control)
            or self.activity != "desktop"
            and self.control
        ):
            raise ValueError("invalid_control")
        if self.application and self.action == "start" and self.activity in ("read", "game"):
            raise ValueError("choose_open_to_launch")
        return self

    def requires_desktop(self):
        return self.action != "start" or self.activity not in ("game", "read")


@lru_cache(maxsize=1)
def machine_id():
    # Store a digest, never the Mac serial number. A copied database does not authorize a new host.
    if platform.system() == "Darwin":
        result = subprocess.run(
            ["/usr/sbin/ioreg", "-rd1", "-c", "IOPlatformExpertDevice"],
            capture_output=True,
            timeout=4,
            text=True,
            check=True,
        )
        match = re.search(r'"IOPlatformUUID"\s*=\s*"([^"]+)"', result.stdout)
        if not match:
            raise ValueError("machine_identity_unavailable")
        value = match[1]
    else:
        value = f"{platform.node()}:{getnode()}"
    return hashlib.sha256(("fairy-home-v1:" + value).encode()).hexdigest()


def resources(root):
    base = next(p for p in (root, *root.parents) if p.exists())
    console = platform.system() == "Darwin" and os.stat("/dev/console").st_uid == os.getuid()
    return {
        "system": platform.system(),
        "architecture": platform.machine(),
        "cores": os.cpu_count(),
        "free_mib": shutil.disk_usage(base).free // 1048576,
        "memory_mib": psutil.virtual_memory().available // 1048576,
        "gui": console,
    }


def recent_activities(history, space="life"):
    """A shared time budget does not imply a shared activity preference."""
    return [
        item["activity"] for item in history
        if item.get("space", "life") == space and item.get("status") != "revoked"
    ][:3]


def choices(prefs, history, blocked, feedback, current):
    """Only owner-rated or declared interests are reinforced. Repetition adds a cooldown."""
    autonomous = [a for a in history if a.get("autonomous")]
    date = current.astimezone(initiative.ZONE).date()
    if (
        sum(
            datetime.fromisoformat(r["created_at"]).astimezone(initiative.ZONE).date() == date
            for r in autonomous
        )
        >= prefs.daily_limit
    ):
        return None
    if autonomous and current - datetime.fromisoformat(autonomous[0]["created_at"]) < timedelta(
        minutes=prefs.interval_minutes
    ):
        return None
    recent = recent_activities(history)
    ranked = []
    for name in prefs.activities:
        if name in blocked or name == "desktop":
            continue
        action = Action(activity=name)
        if action.requires_desktop() and not prefs.desktop_enabled:
            continue
        base = prefs.interests.get(name, 3)
        if not base:
            continue
        boost = int(
            (prefs.temperament, name) in (("playful", "game"), ("quiet", "music"), ("curious", "read"))
        )
        penalty = 2 * recent.count(name) + int(recent[:1] == [name])
        learned = feedback.get(name, 0)
        score = base + boost + learned - penalty
        reason = f"{LABELS[name]}的兴趣值为 {base}，性格加分 {boost}，你的反馈 {learned:+d}，近期重复扣 {penalty}。"
        ranked.append((score, action, reason))
    if ranked:
        ranked.sort(key=lambda item: item[0], reverse=True)
        # Personality can break close calls, but cannot override an explicit exclusion.
        return [item for item in ranked if item[0] >= ranked[0][0] - 1]
    return []


HELP = {
    "skill_unverified": "尝试了可用的操作，尚未取得目标已完成的证据。可以在软件技能中查看或重新学习。",
    "skill_ambiguous": "当前界面的目标不唯一或显示不完整，已停止操作。",
    "stale_control": "窗口内容持续变化，已停止，未使用旧控件。",
    "control_unsupported": "这个控件没有提供可核实的操作方式。",
    "media_extract_failed": "未能提取可核对的文字，请检查格式和本地转写组件。",
    "public_article_unavailable": "页面没有可读取的公开正文，请提供有权使用的视频原件或字幕。",
    "public_https_url_required": "请提供公开的 HTTPS 链接。",
    "source_host_not_allowed": "请先在资料设置中授权来源域名。",
    "local_asr_not_configured": "请配置本机语音识别组件。",
    "ffmpeg_unavailable": "请在后端配置 ffmpeg。",
    "no_new_source": "没有可用的新材料，请在书房或影音目录添加内容。",
    "no_media_evidence": "没有识别到可引用的语音或字幕，请提供文字稿。",
    "login_required": "请在后端 Mac 的官方页面帮我登录或注册，再到求助卡片确认。请勿在聊天里发密码或验证码。",
    "registration_required": "需要你在官方页面注册账号。",
    "payment_required": "这一步需要付费，我已暂停。",
    "subscription_required": "这份内容需要订阅，我已暂停。",
    "verification_required": "页面要求本人完成验证，我已暂停。",
    "public_login": "抖音要求登录，我已停止。请只在官方页面登录。",
    "public_verification": "抖音要求本人验证，我已停止。请只在官方页面处理。",
    "browser_unavailable": "请检查后端 Mac 的隔离浏览器组件。",
    "task_approval": "请在求助卡片中核对这次操作的范围。",
    "mac_execute_not_enabled": "请在 Mac 授权范围中开启应用启动。",
    "application_outside_allowlist": "请把所需的应用加入后端 Mac 的允许列表。",
    "application_not_found": "后端没有可用的目标应用，请帮我检查安装情况。",
    "mac_bridge_helper_unavailable": "请帮我检查后端 Mac 的桌面桥接组件。",
    "accessibility_permission_required": "请在后端 Mac 的隐私与安全性设置里检查辅助功能权限。",
    "screen_recording_permission_required": "请在后端 Mac 上检查屏幕录制权限。",
    "home_source_unavailable": "家里找不到可用的内容，请在对应分类中放入文件。",
    "home_source_too_large": "这份材料超过处理上限，请帮我分段。",
    "book_extract_failed": "这本书暂时读不出来，请检查格式或文字识别组件。",
    "reader_only_format": "内置阅读器暂时读不了这个格式，可以用阅读应用打开。",
    "outcome_unknown": "上次操作的结果不确定。请先核对现场，我不会自动重做。",
    "document_mismatch": "前台文档和目标不一致，请帮我确认打开的文件。",
    "unsafe_focus": "输入焦点不适合操作，请帮我检查当前窗口。",
    "window_ocr_unavailable": "无法精确识别这个窗口，请确认窗口未被最小化。",
    "desktop_guard_required": "当前 Mac 桥接版本不支持桌面操作计划，请先更新桥接程序。",
    "desktop_vision_required": "当前 Mac 桥接版本不支持窗口观察，请先更新桥接程序。",
    "visual_unstable": "目标窗口连续变化，未能确认状态。已停止后续步骤。",
    "visual_condition_unmet": "未确认你指定的窗口条件，已停止后续步骤。",
    "mac_home_control_unavailable": "当前没有可操作的按钮，请核对应用界面。",
    "mac_home_action_denied": "应用与动作不匹配，请在家中选择合适的应用。",
    "application_required": "请在家中选定应用。",
    "application_not_running": "请先打开目标应用。",
    "application_launch_failed": "请检查目标应用能否在这台 Mac 上打开。",
    "resource_low": "后端 Mac 内存或磁盘空间不足，请先检查可用空间。",
    "gui_unavailable": "后端 Mac 还没有可用的桌面会话，请先登录这台电脑。",
    "focus_mismatch": "我没能确认目标窗口在前台，已停止操作。切回原窗口后可以复检，我不会自动重做。",
    "source_revoked": "这份材料已经撤回，请换一份，或手动确认重新收录。",
}


def help_text(activity, code):
    return f"我想{LABELS[activity]}，有件事需要你帮忙。" + HELP.get(
        code, "操作未能核实，请到「Fairy 的家」查看原因。"
    )
