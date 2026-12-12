"""Boundary tests use a fake local subprocess. Never launch or control a real app."""

import json
import subprocess
from unittest.mock import Mock

import pytest
from fairy.home_desktop import HomeDesktop
from fastapi import HTTPException


@pytest.fixture
def mac(tmp_path, monkeypatch):
    helper = tmp_path / "FairyMacBridge"
    helper.touch()
    monkeypatch.setenv("FAIRY_MAC_BRIDGE_EXECUTABLE", str(helper))
    monkeypatch.setenv("FAIRY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("FAIRY_TOKEN", "never-pass-me")
    config = {"mac_execute": True, "mac_allowed_apps": ["Safari"], "mac_allowed_paths": []}
    monkeypatch.setattr("fairy.mac_bridge.MacBridge._config", lambda self: config)

    def response(args, **kwargs):
        assert args == [str(helper), "home"]
        assert not kwargs.get("shell") and "FAIRY_TOKEN" not in kwargs["env"]
        assert 0 < kwargs["timeout"] <= 30
        request = json.loads(kwargs["input"])
        proof = {
            "open": "foreground_verified",
            "observe": "foreground_observed",
            "scan": "window_ocr_observed",
            "click": "button_pressed",
        }.get(request["action"], "input_posted_effect_unverified")
        return subprocess.CompletedProcess(
            args,
            0,
            json.dumps(
                {
                    "bundle_id": request["bundle_id"],
                    "activity": request["activity"],
                    "action": request["action"],
                    "focus_verified": True,
                    "verification": proof,
                    "observation": "正在播放",
                    "private": "discard",
                }
            ),
        )

    runner = Mock(side_effect=response)
    monkeypatch.setattr("fairy.home_desktop.subprocess.run", runner)
    return HomeDesktop(None), config, runner


def test_requires_mac_permission_and_allowlisted_application(mac):
    desktop, config, runner = mac
    config["mac_execute"] = False
    with pytest.raises(HTTPException, match="mac_execute_not_enabled"):
        desktop.perform("douyin")
    config["mac_execute"] = True
    with pytest.raises(HTTPException, match="application_outside_allowlist"):
        desktop.perform("desktop", application="com.apple.Terminal")
    with pytest.raises(HTTPException, match="application_outside_allowlist"):
        desktop.perform("video")
    runner.assert_not_called()


@pytest.mark.parametrize("kind,player,pid,path", [
    ("video", "QuickTime Player", 0, "/tmp/file.mov"),
    ("video", "QuickTime Player", True, "/tmp/file.mov"),
    ("video", "QuickTime Player", 7, ""),
    ("read", "QuickTime Player", 7, "/tmp/book.txt"),
    ("video", "VLC", 7, "/tmp/file.mov"),
])
def test_internal_player_press_refuses_ambiguous_targets(mac, kind, player, pid, path):
    desktop, config, runner = mac
    config["mac_allowed_apps"] = ["QuickTime Player", "VLC"]
    with pytest.raises(HTTPException) as error:
        desktop.perform(kind, "play_file", application=player, expected_pid=pid, path=path)
    assert error.value.detail == "mac_home_action_denied"
    runner.assert_not_called()


@pytest.mark.parametrize(
    "activity,action,application,bundle",
    [
        ("douyin", "open", "Safari", "com.apple.Safari"),
        ("douyin", "next", "com.google.Chrome", "com.google.Chrome"),
        ("read", "previous", "Books", "com.apple.iBooksX"),
        ("music", "play_pause", "Music", "com.apple.Music"),
        ("video", "play_pause", "QuickTime Player", "com.apple.QuickTimePlayerX"),
        ("game", "up", "Chess", "com.apple.Chess"),
    ],
)
def test_one_verified_action_in_the_selected_app(mac, activity, action, application, bundle):
    desktop, config, runner = mac
    config["mac_allowed_apps"] = [application]
    result = desktop.perform(activity, action)
    assert result["bundle_id"] == bundle
    assert result["action"] == action and result["observation"] == "正在播放"
    assert "private" not in result
    if action != "open":
        assert result["verification"] == "input_posted_effect_unverified"
    runner.assert_called_once()
    request = json.loads(runner.call_args.kwargs["input"])
    assert request["bundle_id"] == bundle and "url" not in request


def test_explicit_desktop_app_and_calculator_button(mac):
    desktop, config, runner = mac
    config["mac_allowed_apps"] = ["com.tencent.xinWeChat", "Calculator"]
    assert desktop.perform("desktop", application="com.tencent.xinWeChat")["focus_verified"]
    result = desktop.perform("desktop", "click", application="Calculator", control="7")
    assert result["verification"] == "button_pressed"
    assert json.loads(runner.call_args.kwargs["input"])["control"] == "7"


@pytest.mark.parametrize(
    "activity,action,fields",
    [
        ("desktop", "open", {}),
        ("desktop", "send", {"application": "com.tencent.xinWeChat"}),
        ("desktop", "click", {"application": "com.tencent.xinWeChat", "control": "7"}),
        ("desktop", "click", {"application": "Calculator", "control": "paste"}),
        ("desktop", "open", {"application": "Safari", "path": "https://example.org"}),
        ("douyin", "open", {"application": "com.apple.Terminal"}),
        ("douyin", "key", {"control": "return"}),
        ("game", "space", {"application": "Chess"}),
        ("video", "play_pause", {"application": "Safari"}),
    ],
)
def test_rejects_unbounded_or_mismatched_commands(mac, activity, action, fields):
    desktop, config, runner = mac
    config["mac_allowed_apps"] += ["Chess", "Calculator", "com.tencent.xinWeChat", "com.apple.Terminal"]
    with pytest.raises(HTTPException):
        desktop.perform(activity, action, **fields)
    runner.assert_not_called()


@pytest.mark.parametrize(
    "folder,file,activity,app",
    [
        ("书房", "书.pdf", "read", "Preview"),
        ("文档", "书.txt", "read", "TextEdit"),
        ("音乐", "曲.mp3", "music", "Music"),
        ("视频", "片.mp4", "video", "QuickTime Player"),
    ],
)
def test_opens_only_matching_local_files_from_fairys_library(
    mac, tmp_path, folder, file, activity, app
):
    desktop, config, runner = mac
    config["mac_allowed_apps"] += [app]
    source = tmp_path / "fairy" / folder / file
    source.parent.mkdir(parents=True)
    source.write_bytes(b"content")
    desktop.perform(activity, path=str(source))
    assert json.loads(runner.call_args.kwargs["input"])["path"] == str(source.resolve())


def test_outside_files_need_a_grant_and_links_cannot_escape(mac, tmp_path):
    desktop, config, runner = mac
    config["mac_allowed_apps"] = ["Music"]
    music = tmp_path / "fairy" / "音乐"
    music.mkdir(parents=True)
    external = tmp_path / "outside.mp3"
    external.write_bytes(b"music")
    (music / "symlink.mp3").symlink_to(external)
    (music / "hardlink.mp3").hardlink_to(external)
    (music / "run.command").touch()
    for path in [
        external,
        music / "symlink.mp3",
        music / "hardlink.mp3",
        music / "run.command",
        "rel.mp3",
    ]:
        with pytest.raises(HTTPException):
            desktop.perform("music", path=str(path))
    runner.assert_not_called()
    (music / "hardlink.mp3").unlink()
    config["mac_allowed_paths"] = [str(tmp_path)]
    assert desktop.perform("music", path=str(external))["focus_verified"]


@pytest.mark.parametrize(
    "output",
    [
        "invalid-json",
        "null",
        "[]",
        "{}",
        '{"focus_verified":false}',
        '{"focus_verified":true,"bundle_id":"com.apple.Terminal","action":"next"}',
    ],
)
def test_does_not_report_success_from_unverified_output(mac, output):
    desktop, _, runner = mac
    runner.side_effect = None
    runner.return_value = subprocess.CompletedProcess([], 0, output)
    with pytest.raises(HTTPException, match="mac_home_invalid_output"):
        desktop.perform("douyin", "next")


@pytest.mark.parametrize(
    "code", ["focus_mismatch", "login_required", "accessibility_permission_required"]
)
def test_error_propagation_and_no_retries(mac, code):
    desktop, _, runner = mac
    runner.side_effect = None
    runner.return_value = subprocess.CompletedProcess([], 1, "", code + "\n")
    with pytest.raises(HTTPException, match=code):
        desktop.perform("douyin", "next")
    runner.assert_called_once()


def test_unknown_stderr_and_timeouts_do_not_leak_or_retry(mac):
    desktop, _, runner = mac
    runner.side_effect = [
        subprocess.CompletedProcess([], 1, "", "private details"),
        subprocess.TimeoutExpired("private details", 5),
    ]
    for _ in range(2):
        with pytest.raises(HTTPException) as exc:
            desktop.perform("douyin")
        assert "private details" not in str(exc.value)
    assert runner.call_count == 2


def test_scan_is_bounded_to_the_game_or_douyin_and_requires_tcc(mac):
    desktop, config, runner = mac
    config["mac_allowed_apps"] += ["Calculator", "Chess"]
    with pytest.raises(HTTPException):
        desktop.perform("desktop", "scan", application="Calculator")
    runner.assert_not_called()
    for activity in ["douyin", "game"]:
        assert desktop.perform(activity, "scan")["verification"] == "window_ocr_observed"
    runner.side_effect = None
    runner.return_value = subprocess.CompletedProcess([], 1, "", "screen_recording_permission_required")
    with pytest.raises(HTTPException, match="screen_recording_permission_required"):
        desktop.perform("douyin", "scan")


def test_helper_status_separates_capability_from_permission(mac, monkeypatch):
    desktop, _, _ = mac
    bridge = desktop.bridge
    monkeypatch.setattr(bridge, "_sw_vers", lambda: ("14", "build"))
    monkeypatch.setattr(
        bridge,
        "_helper_status",
        lambda: {
            "home_actions": True,
            "home_window_ocr": True,
            "tcc": {"accessibility": False, "screen_recording": False},
        },
    )
    status = bridge.status()
    assert status["home_actions"] and status["home_window_ocr"]
    assert not status["accessibility_permission"] and not status["screen_recording_permission"]
    monkeypatch.setattr(bridge, "_helper_status", lambda: None)
    assert not bridge.status()["home_actions"] and not bridge.status()["home_window_ocr"]


def test_explicit_media_cannot_bypass_home_discovery_guards(mac, tmp_path):
    desktop, config, runner = mac
    config["mac_allowed_apps"] = ["TextEdit"]
    library = tmp_path / "fairy" / "书房"
    library.mkdir(parents=True)
    (library / "book.txt").write_text("公开")
    (library / "alias.txt").symlink_to(library / "book.txt")
    (library / ".hidden.txt").write_text("私人")
    for path in [library / ".hidden.txt", library / "alias.txt"]:
        with pytest.raises(HTTPException):
            desktop.perform("read", path=str(path))
    runner.assert_not_called()


def test_arbitrary_allowlisted_app_resolves_only_its_own_bundle(mac, tmp_path, monkeypatch):
    import plistlib

    desktop, config, runner = mac
    app = tmp_path / "Example.app"
    (app / "Contents").mkdir(parents=True)
    (app / "Contents" / "Info.plist").write_bytes(
        plistlib.dumps({"CFBundleIdentifier": "org.example.App"})
    )
    config["mac_allowed_apps"] = [str(app)]
    monkeypatch.setattr(
        desktop.bridge,
        "applications",
        lambda: {"applications": [{"name": "Example", "bundle_path": str(app), "allowed": True}]},
    )
    result = desktop.perform("desktop", "observe", application="Example")
    assert result["bundle_id"] == "org.example.App"
    assert json.loads(runner.call_args.kwargs["input"])["app_path"] == str(app)


def test_game_cannot_target_a_browser_and_chinese_names_resolve_to_fixed_bundles(mac):
    desktop, config, runner = mac
    config["mac_allowed_apps"] += ["计算器"]
    with pytest.raises(HTTPException):
        desktop.perform("game", "scan", application="Safari")
    runner.assert_not_called()
    assert (
        desktop.perform("desktop", "click", application="计算器", control="+")["bundle_id"]
        == "com.apple.calculator"
    )


def test_music_and_video_prefer_vlc_for_its_container_formats(mac, tmp_path):
    desktop, config, _ = mac
    config["mac_allowed_apps"] = ["QuickTime Player", "Music", "VLC"]
    for folder, name, activity in [("音乐", "曲.ogg", "music"), ("视频", "电影.mkv", "video")]:
        source = tmp_path / "fairy" / folder / name
        source.parent.mkdir(parents=True)
        source.write_bytes(b"content")
        assert desktop.perform(activity, path=str(source))["application"] == "VLC"


def test_owner_api_verifies_single_scan_without_persisting_helper_text(
    owner_app, monkeypatch, tmp_path
):
    """Exercise config, HomeService, the helper protocol and idempotency together."""
    _, client = owner_app
    helper = tmp_path / "TestBridge"
    helper.touch()
    monkeypatch.setenv("FAIRY_MAC_BRIDGE_EXECUTABLE", str(helper))
    monkeypatch.setattr("fairy.home.machine_id", lambda: "isolated-test-mac")
    monkeypatch.setattr(
        "fairy.home.resources", lambda _: {"gui": True, "free_mib": 2048, "memory_mib": 4096}
    )
    client.put(
        "/v2/home/preferences",
        json={
            "enabled": True,
            "desktop_enabled": True,
            "activities": ["douyin"],
        },
    ).raise_for_status()

    def scan(key):
        return (
            client.post(
                "/v2/home/actions",
                headers={"Idempotency-Key": key},
                json={
                    "activity": "douyin",
                    "action": "scan",
                },
            )
            .raise_for_status()
            .json()
        )

    runner = Mock(
        return_value=subprocess.CompletedProcess(
            [],
            0,
            json.dumps(
                {
                    "activity": "douyin",
                    "action": "scan",
                    "bundle_id": "com.apple.Safari",
                    "focus_verified": True,
                    "verification": "window_ocr_observed",
                    "observation": "private label",
                }
            ),
        )
    )
    monkeypatch.setattr("fairy.home_desktop.subprocess.run", runner)
    assert scan("no-scope")["verification"] == "mac_execute_not_enabled"
    runner.assert_not_called()
    client.put(
        "/v2/config",
        json={
            "revision": 0,
            "mac_execute": True,
            "mac_allowed_apps": ["Safari"],
        },
    ).raise_for_status()
    action = scan("verified-scan")
    assert action["status"] == "completed" and action["verification"] == "window_ocr_observed"
    assert scan("verified-scan")["id"] == action["id"]
    assert "private label" not in client.get("/v2/home/status").raise_for_status().text
    runner.assert_called_once()


@pytest.mark.parametrize(
    "code,payload,expected",
    [
        (0, '{"idle":true}', True),
        (0, '{"idle":false}', False),
        (0, '{"idle":1}', False),
        (0, '{"idle":"true"}', False),
        (0, "[]", False),
        (0, "not json", False),
        (0, "[" * 10000, False),
        (1, '{"idle":true}', False),
    ],
)
def test_desktop_idle_reports_only_a_verified_boolean(tmp_path, monkeypatch, code, payload, expected):
    from fairy.home_desktop import desktop_idle

    helper = tmp_path / "FairyMacBridge"
    helper.touch()
    monkeypatch.setenv("FAIRY_MAC_BRIDGE_EXECUTABLE", str(helper))
    probe = Mock(return_value=subprocess.CompletedProcess([], code, payload))
    monkeypatch.setattr("fairy.home_desktop.subprocess.run", probe)
    assert desktop_idle() is expected
    assert probe.call_args.args[0] == [str(helper), "home-idle"]
    assert 0 < probe.call_args.kwargs["timeout"] <= 3


def test_desktop_idle_denies_missing_helper_or_timeout(tmp_path, monkeypatch):
    from fairy.home_desktop import desktop_idle

    helper = tmp_path / "missing"
    monkeypatch.setenv("FAIRY_MAC_BRIDGE_EXECUTABLE", str(helper))
    assert not desktop_idle()
    helper.touch()
    probe = Mock(side_effect=subprocess.TimeoutExpired("home-idle", 2))
    monkeypatch.setattr("fairy.home_desktop.subprocess.run", probe)
    assert not desktop_idle()
    probe.assert_called_once()


def test_uses_the_service_bound_home_instead_of_the_default(mac, tmp_path):
    from fairy.home_storage import FairyHome

    desktop, config, _ = mac
    config["mac_allowed_apps"] = ["Music"]
    home = FairyHome()
    home.data_root = tmp_path / "bound"
    home.root = home.data_root / "fairy"
    desktop.bridge.service = Mock(storage=home)
    source = home.root / "音乐" / "听.mp3"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"song")
    assert desktop.perform("music", "open", path=str(source))["focus_verified"]


def test_only_summary_markers_pass_the_persistence_boundary():
    from fairy.home_desktop import public_observation

    assert public_observation("识别到 16 处文字 · 播放 · 下一条") == "识别到 16 处文字 · 播放 · 下一条"
    assert not public_observation("识别到 3 处文字 · 私人账号")
