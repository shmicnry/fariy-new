"""One permission-checked action in a selected macOS app on Fairy's host."""

from __future__ import annotations

import json
import plistlib
import re
import stat
import subprocess
from pathlib import Path

from .bridge_process import run_bridge
from .document_extract import mac_bridge_helper
from .home_storage import EXTENSIONS, FairyHome, _media_kind
from .mac_bridge import MacBridge, application_grants
from .service import fail

# The helper independently checks activity, target, document origin and key mapping.
_APPLICATIONS = {
    "Safari": "com.apple.Safari",
    "Google Chrome": "com.google.Chrome",
    "Preview": "com.apple.Preview",
    "Books": "com.apple.iBooksX",
    "TextEdit": "com.apple.TextEdit",
    "Music": "com.apple.Music",
    "QuickTime Player": "com.apple.QuickTimePlayerX",
    "TV": "com.apple.TV",
    "VLC": "org.videolan.vlc",
    "Chess": "com.apple.Chess",
    "Calculator": "com.apple.calculator",
    "WeChat": "com.tencent.xinWeChat",
}
_LOCALIZED = {
    "Safari": "Safari浏览器",
    "Google Chrome": "谷歌浏览器",
    "Preview": "预览",
    "Books": "图书",
    "TextEdit": "文本编辑",
    "Music": "音乐",
    "QuickTime Player": "QuickTime 播放器",
    "Chess": "国际象棋",
    "Calculator": "计算器",
    "WeChat": "微信",
}
_TARGETS = {
    "douyin": ("Safari", "Google Chrome"),
    "read": ("Preview", "Books", "TextEdit"),
    "music": ("Music", "QuickTime Player", "VLC"),
    "video": ("QuickTime Player", "TV", "VLC"),
    "game": ("Chess",),
    "desktop": (),
}
CONTROLS = {
    "douyin": {"next", "previous", "play_pause", "scan"},
    "read": {"next", "previous"},
    "music": {"play_pause"},
    "video": {"play_pause"},
    "game": {"up", "down", "left", "right", "scan"},
    "desktop": {"click"},
}
# Only this fixed vocabulary is safe to persist, even when using a custom helper.
_MARKERS = frozenset(
    (
        "播放",
        "暂停",
        "下一条",
        "上一条",
        "推荐",
        "下一页",
        "上一页",
        "继续",
        "开始",
        "得分",
        "关卡",
        "胜利",
        "失败",
        "游戏结束",
        "Play",
        "Pause",
        "Game Over",
    )
)


def public_observation(content: str) -> str:
    if not content:
        return ""
    count, *markers = content.split(" · ")
    if not re.fullmatch("识别到 [0-9]{1,6} 处文字", count) or not set(markers) <= _MARKERS:
        return ""
    return content


_CALCULATOR = set("0123456789+-×÷=.") | {"AC"}
_ERRORS = {
    "accessibility_permission_required": 403,
    "screen_recording_permission_required": 403,
    "window_ocr_unavailable": 409,
    "application_not_found": 404,
    "application_not_running": 409,
    "target_not_frontmost": 409,
    "application_launch_failed": 503,
    "document_mismatch": 409,
    "focus_mismatch": 409,
    "desktop_interrupted": 409,
    "unsafe_focus": 409,
    "login_required": 409,
    "mac_home_action_denied": 403,
    "mac_home_control_unavailable": 409,
    "mac_home_input_failed": 503,
    "outcome_unknown": 503,
    "home_source_unavailable": 409,
}


def desktop_idle() -> bool:
    """Only an affirmative local GUI probe may release an automatic desktop action."""
    try:
        process = run_bridge(mac_bridge_helper(), "home-idle", timeout=2)
        if process.returncode or not process.stdout or len(process.stdout) > 128:
            return False
        result = json.loads(process.stdout)
    except (ValueError, OSError, subprocess.SubprocessError):
        return False
    return isinstance(result, dict) and result.get("idle") is True


def _media_file(activity, path, allowed, home):
    source = Path(path)
    if activity not in EXTENSIONS or not source.is_absolute():
        fail(422, "invalid_home_media_path")
    try:
        target = source.resolve(strict=True)
        info = target.stat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or target.suffix.lower() not in EXTENSIONS[activity]
        ):
            fail(403, "home_source_unavailable")
        root = home.root
        if source.is_relative_to(root):
            # A manually selected path must meet the same rules as discovery.
            parts = source.relative_to(root).parts
            if (
                root.is_symlink()
                or home.data_root.is_symlink()
                or _media_kind(parts, v12=home.v12) != activity
                or root.resolve().joinpath(*parts) != target
            ):
                fail(403, "home_source_unavailable")
        # A grant covering an ancestor of the home must not let an external
        # alias re-enter it without the shelf checks above.
        elif target.is_relative_to(root.resolve()) or not any(
            directory.is_absolute()
            and directory.is_dir()
            and directory.resolve(strict=True) in target.parents
            for directory in map(Path, allowed)
        ):
            fail(403, "path_outside_allowlist")
        return {"path": str(target), "device": info.st_dev, "inode": info.st_ino}
    except (OSError, ValueError, RuntimeError):
        fail(404, "home_source_unavailable")


def _target_names(activity, path):
    suffix = Path(path).suffix.lower() if path else ""
    if activity == "read" and suffix:
        return {".pdf": ("Preview", "Books"), ".epub": ("Books",)}.get(suffix, ("TextEdit",))
    if suffix in {".mkv", ".webm", ".ogg", ".flac"}:
        return ("VLC", *[name for name in _TARGETS[activity] if name != "VLC"])
    return _TARGETS[activity]


def allowed_target(name, application, allowed):
    """Resolve only a known application without probing the filesystem or GUI."""
    aliases = (name, _APPLICATIONS[name], _LOCALIZED.get(name, name))
    for grant in allowed:
        app_path = grant if grant.startswith("/") and grant.endswith(".app") else ""
        if grant not in aliases and not (app_path and Path(grant).stem == name):
            continue
        if not application or application in aliases or application == grant:
            return name, _APPLICATIONS[name], app_path


class HomeDesktop:
    def __init__(self, service, *, before_dispatch=None, require_idle=False, bind_window=False, live=False,
                 before_issue=None):
        self.before_issue = before_issue
        self.live = live
        self.bridge = MacBridge(service)
        self.before_dispatch = before_dispatch or (self.bridge.require_desktop if service is not None else None)
        self.require_idle = require_idle
        self.bind_window = bind_window
        # Private to one browse() call. Never expose native IDs in a receipt.
        self._window = None

    def _target(self, activity, application, path, allowed):
        names = _target_names(activity, path)
        if activity == "desktop" and not application:
            fail(422, "application_required")
        if application and activity in {"desktop", "game"}:
            names = tuple(_APPLICATIONS)
        for name in names:
            if target := allowed_target(name, application, allowed):
                if activity == "game" and name != "Chess":
                    fail(403, "mac_home_action_denied")
                return target

        # Other owner-selected apps may be opened or observed. The helper only
        # posts directional keys after verifying the app's macOS game category.
        if activity in {"desktop", "game"} and application:
            if application in allowed and re.fullmatch(r"[\w-]+(?:\.[\w-]+)+", application):
                return application, application, ""
            for item in self.bridge.applications()["applications"]:
                app_path = item["bundle_path"]
                if not item["allowed"] or application not in (item["name"], app_path):
                    continue
                try:
                    with (Path(app_path) / "Contents/Info.plist").open("rb") as handle:
                        bundle = plistlib.load(handle).get("CFBundleIdentifier")
                    if isinstance(bundle, str) and bundle:
                        return item["name"], bundle, app_path
                except (OSError, ValueError, plistlib.InvalidFileException):
                    break
        fail(403, "application_outside_allowlist")

    def perform(
        self,
        activity,
        action="open",
        *,
        application="",
        path="",
        control="",
        post_id="",
        expected_pid=None,
        visual=False,
        prepare_probe=False,
        _transition_hint=None,
    ):
        config = self.bridge._config()
        if not config.get("mac_execute"):
            fail(409, "mac_execute_not_enabled")
        # Internal only. The public Action model does not accept a path or PID.
        player = action == "play_file"
        if prepare_probe and (not self.require_idle or activity not in ("desktop", "douyin")
                              or action != "observe" or self.bind_window):
            fail(422, "mac_home_action_denied")
        pointing = action == "point"
        if pointing and (not self.live or not self.require_idle or activity != "desktop" or application != "Calculator"):
            fail(403, "mac_home_action_denied")
        if visual and (visual is not True or action != "scan" or self.bind_window
                       or activity not in ("desktop", "douyin", "game")
                       or activity == "desktop" and application != "Calculator"):
            fail(422, "mac_home_action_denied")
        if player and not (
            application == "QuickTime Player"
            and path
            and activity in ("music", "video")
            and type(expected_pid) is int
            and 0 < expected_pid < 2**31
        ):
            fail(422, "mac_home_action_denied")
        if (
            activity not in CONTROLS
            or not player
            and not visual and not pointing
            and action not in {"open", "observe"} | CONTROLS[activity]
            or not player
            and expected_pid is not None
            or (control and action != "click" and not pointing)
            or (path and action != "open" and not player)
            or not isinstance(post_id, str)
            or (
                post_id
                and (
                    activity != "douyin"
                    or action not in ("open", "next")
                    or not re.fullmatch(r"[0-9]{1,32}", post_id)
                )
            )
        ):
            fail(422, "mac_home_action_denied")
        media = {}
        if path:
            home = getattr(self.bridge.service, "storage", None) or FairyHome()
            media = _media_file(activity, path, config.get("mac_allowed_paths", []), home)
        name, bundle, app_path = self._target(
            activity, application, media.get("path"),
            application_grants(config) if action in ("open", "observe") or activity in ("music", "video", "douyin", "read")
            else config.get("mac_allowed_apps", [])
        )
        if player and app_path:
            # V7 only accepts bundle-pinned play_file. Do not silently widen
            # a path-specific grant or send a command the helper must reject.
            fail(409, "player_path_control_unavailable")
        if action in ("click", "point") and (name != "Calculator" or control not in _CALCULATOR):
            fail(403, "mac_home_action_denied")
        target = {"activity": activity, "action": action, "bundle_id": bundle}
        request = {**target, **media}
        if prepare_probe:
            if name not in _APPLICATIONS or name == "WeChat":
                fail(403, "mac_home_action_denied")
            request["prepare_probe"] = True
        if self.require_idle:
            request["require_idle"] = True
        if visual:
            request["visual_state"] = True
            if self._window:
                request["expected_window"] = self._window
        if self.bind_window:
            if (activity != "douyin" or action not in ("open", "observe", "next")
                    or (action == "open") != (self._window is None)
                    or action == "next" and not post_id):
                fail(409, "document_mismatch")
            request["bind_window"] = True
            if self._window:
                request["expected_window"] = self._window
        if player:
            request["expected_pid"] = expected_pid
        if post_id:
            request["post_id"] = post_id
        if app_path:
            request["app_path"] = app_path
        if control:
            request["control"] = control
        if self.before_dispatch:
            self.before_dispatch()
        try:
            if self.live:
                from .mac_bridge_live import home_action

                if not self.before_dispatch:
                    fail(409, "desktop_guard_required")
                reply = home_action(mac_bridge_helper(), request, check=self.before_dispatch,
                                    before_issue=self.before_issue)
                process = subprocess.CompletedProcess(["home-live"], 0, reply, "")
            else:
                if self.before_issue and action in ("click", "open"):
                    self.before_issue(action)
                process = run_bridge(
                    mac_bridge_helper(),
                    "home",
                    payload=json.dumps(request),
                    timeout=30 if action == "scan" else 15,
                )
        except subprocess.TimeoutExpired:
            fail(504, "mac_home_timeout")
        except (ValueError, OSError):
            fail(503, "mac_bridge_helper_unavailable")
        if process.returncode:
            code = process.stderr.strip().splitlines()[-1] if process.stderr.strip() else ""
            if code.startswith("usage: FairyMacBridge "):
                fail(503, "mac_bridge_helper_unavailable")
            if code in _ERRORS:
                fail(_ERRORS[code], code)
            fail(503, "mac_home_action_failed")
        try:
            result = json.loads(process.stdout)
        except (ValueError, RecursionError):
            fail(503, "mac_home_invalid_output")
        proof = {
            "open": "foreground_verified",
            "observe": "foreground_observed",
            "scan": "calculator_controls_observed" if visual and activity == "desktop" else "window_ocr_observed",
            "click": "button_pressed",
            "point": "button_highlighted",
            "play_file": "button_pressed",
        }.get(action, "input_posted_effect_unverified")
        if (
            not isinstance(result, dict)
            or result.get("focus_verified") is not True
            or self.require_idle and result.get("idle_guarded") is not True
            or any(result.get(key) != value for key, value in target.items())
            or result.get("verification") != proof
            or not isinstance(result.get("observation"), str)
        ):
            fail(503, "mac_home_invalid_output")
        if pointing and (result["observation"] or result.get("post_id")):
            fail(503, "mac_home_invalid_output")
        if self.bind_window or visual:
            token = result.get("window_token")
            if (not isinstance(token, str) or not re.fullmatch(r"[1-9][0-9]{0,9}:[1-9][0-9]{0,9}", token)
                    or int(token.split(":")[0]) >= 2**31 or int(token.split(":")[1]) >= 2**32):
                fail(503, "mac_home_invalid_output")
            if self._window and token != self._window:
                if action == "next":
                    fail(503, "outcome_unknown")
                fail(409, "document_mismatch")
            self._window = token
        if visual:
            from .desktop_vision import validate

            if result["observation"] or result.get("post_id"):
                fail(503, "mac_home_invalid_output")
            return {**target, "application": name, "verification": proof,
                    "visual_state": validate(result.get("visual_state"), activity)}
        feed = {}
        observation = result["observation"][:500]
        if activity == "douyin":
            if observation != "正在播放":
                observation = public_observation(observation)
            observed = result.get("post_id", "")
            if not isinstance(observed, str) or not re.fullmatch(r"[0-9]{0,32}", observed):
                fail(503, "mac_home_invalid_output")
            if action == "open" and post_id and observed != post_id:
                fail(409, "document_mismatch")
            if observed and action in ("open", "observe"):
                feed["post_id"] = observed
            # The bridge samples the same window just after the key. This is
            # only a consistency check, never a verified post in a receipt.
            if observed and action == "next" and post_id and _transition_hint is not None:
                _transition_hint(observed)
        return {
            **target,
            **feed,
            "application": name,
            "focus_verified": True,
            "verification": proof,
            "observation": observation,
        }
