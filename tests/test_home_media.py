"""Use an isolated home, synthetic sources and the local bridge protocol with a fake transport."""

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from fairy import home_library, home_media
from fairy.home import HomeService
from fairy.home_policy import Action, HomePreferences
from fairy.home_spaces import Policy, configure
from fairy.store import Record, Store
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from tests.db import postgres_url
from tests.test_media_extract import wav_bytes

QT = "com.apple.QuickTimePlayerX"


def tree(name="晨曲.wav", button="播放", clock="00:00", *, pid=12, bundle=QT, extra=None):
    return {
        "bundle_id": bundle,
        "pid": pid,
        "nodes": [
            {"role": "AXApplication", "depth": 0},
            {"role": "AXWindow", "title": name, "depth": 1},
            {"role": "AXButton", "description": button, "enabled": True, "depth": 3},
            {"role": "AXStaticText", "value": clock, "depth": 4},
            {"role": "AXStaticText", "value": "与本次操作无关的私密标签", "depth": 4},
            *(extra or []),
        ],
    }


@pytest.fixture
def media(tmp_path, monkeypatch):
    monkeypatch.delenv("FAIRY_DATA_ROOT", raising=False)
    monkeypatch.setattr("fairy.home.machine_id", lambda: "media-test-host")
    monkeypatch.setattr("fairy.home_media.desktop_idle", lambda: True)
    monkeypatch.setattr("fairy.home_media.sleep", lambda _: None)
    env = {"gui": True, "free_mib": 2048, "memory_mib": 4096}
    monkeypatch.setattr("fairy.home.resources", lambda _: env)
    monkeypatch.setattr("fairy.home_media.resources", lambda _: env)
    from fairy import embodiment
    db = Store(postgres_url())
    assert embodiment.bind(db)
    home = HomeService(db)
    home.configure_home(
        HomePreferences(
            enabled=True,
            desktop_enabled=True,
            autonomous=True,
            activities=["music", "video", "read"],
        )
    )
    home.storage.save_source("music", "晨曲.wav", wav_bytes())
    home.storage.save_source("video", "雾.mov", b"mock movie for the simulated bridge")
    home.storage.save_source("read", "日记.txt", ("窗外正在下雨。" * 530 + "窗外转晴。").encode())
    home.storage.save_source("music", "工作音频.wav", wav_bytes(), space="work")
    app = FastAPI()

    def owner(authorization: str = Header("")):
        if authorization != "owner":
            raise HTTPException(403)

    app.include_router(home_media.media_routes(home, owner))
    config = {
        "mac_execute": True,
        "mac_allowed_apps": ["Music", "QuickTime Player", "TextEdit", "VLC"],
    }
    monkeypatch.setattr("fairy.mac_bridge.MacBridge._config", lambda _: config)
    helper = tmp_path / "TestBridge"
    helper.touch()
    monkeypatch.setenv("FAIRY_MAC_BRIDGE_EXECUTABLE", str(helper))
    state = SimpleNamespace(
        home=home,
        controls=[],
        trees=[],
        probes=[],
        config=config,
        env=env,
        trusted=True,
        native_play=False,
        after_probe=None,
    )

    def fake(_exe, command, *args, **kwargs):
        if command == "status":
            result = {
                "bridge": "fairy-mac-bridge",
                "home_actions": True,
                "quicktime_control": state.native_play,
                "version": "0.2.4",
                "tcc": {"accessibility": state.trusted},
            }
        elif command == "ax-tree":
            assert args == (QT,)
            state.probes.append(args[0])
            assert state.trees, "unexpected unscripted AX probe"
            result = state.trees.pop(0)
            if state.after_probe:
                state.after_probe()
        else:
            assert command == "home"
            request = json.loads(kwargs["payload"])
            state.controls.append(request)
            proof = {
                "open": "foreground_verified",
                "observe": "foreground_observed",
                "play_file": "button_pressed",
            }.get(request["action"], "input_posted_effect_unverified")
            result = dict(
                request, focus_verified=True, verification=proof, observation="其他窗口敏感内容"
            )
        return subprocess.CompletedProcess([], 0, json.dumps(result), "")

    monkeypatch.setattr("fairy.home_desktop.run_bridge", fake)
    monkeypatch.setattr("fairy.mac_bridge.run_bridge", fake)
    with TestClient(app, headers={"Authorization": "owner"}) as client:
        state.client = client
        yield state
    db.engine.dispose()


def run(media, activity="music", **kwargs):
    return media.home.run(Action(activity=activity, **kwargs))


def posted(media):
    return [item["action"] for item in media.controls if item["action"] != "observe"]


def test_start_prefers_quicktime_plays_once_and_verifies_elapsed_clock(media):
    media.trees = [tree(), tree(), tree(button="暂停", clock="00:01")]
    result = run(media)
    assert result["verification"] == "playback_progress_verified"
    assert result["media"]["start"] == 0 and result["media"]["end"] == 1
    assert posted(media) == ["open", "play_pause"]
    assert all(item["bundle_id"] == QT for item in media.controls)
    assert Path(media.controls[0]["path"]).name == "晨曲.wav"
    for private in ["私密标签", "敏感内容", "工作音频", media.controls[0]["path"]]:
        assert private not in str(result) + media.client.get("/home/media").text


def qt_toggle(clock="00:00", label="播放/暂停", duration="00:18"):
    frame = tree(
        clock=clock, extra=[{"role": "AXStaticText", "description": "时间长度", "value": duration}]
    )
    frame["nodes"][2].update(role="AXCheckBox", description=label)
    frame["nodes"][3]["description"] = "经过时间"
    return frame


def test_quicktime_actual_toggle_and_elapsed_clock(media):
    media.native_play = True
    media.trees = [qt_toggle(), qt_toggle(), qt_toggle("00:01")]
    assert run(media)["verification"] == "playback_progress_verified"
    assert posted(media) == ["open", "play_file"]
    (play,) = (x for x in media.controls if x["action"] == "play_file")
    assert play["path"] == media.controls[0]["path"] and play["expected_pid"] == 12


@pytest.mark.parametrize("native", [True, False])
def test_path_only_quicktime_grant_never_sends_incompatible_control(media, native):
    app = "/System/Applications/QuickTime Player.app"
    media.config["mac_allowed_apps"] = [app]
    media.native_play = native
    media.trees = [qt_toggle(), qt_toggle(), qt_toggle("00:01")]
    result = run(media)
    assert posted(media) == ["open"]
    assert all(item.get("app_path") == app for item in media.controls)
    assert result["verification"] == "playback_unverified"
    assert result["media"] == {
        "state": "unverified", "input_receipt": "none", "reason": "control_unavailable",
    }


def test_old_quicktime_toggle_cannot_fall_back_to_sending_space(media):
    media.trees = [qt_toggle(), qt_toggle()]
    assert run(media)["verification"] == "playback_unverified"
    assert posted(media) == ["open"]


def test_quicktime_moving_toggle_never_pauses_autoplay(media):
    media.trees = [qt_toggle(label="Play/Pause"), qt_toggle("00:01", label="Play/Pause")]
    assert run(media)["verification"] == "playback_progress_verified"
    assert posted(media) == ["open"]


@pytest.mark.parametrize(
    "frames",
    [
        [qt_toggle(""), qt_toggle("")],
        [qt_toggle(label="切换全屏幕")],
        [qt_toggle("00:03"), qt_toggle("00:01")],
        [qt_toggle(), qt_toggle(duration="00:34")],
        [qt_toggle(), qt_toggle("00:09")],
    ],
)
def test_quicktime_unknown_or_conflicting_clock_never_toggles(media, frames):
    media.trees = list(frames)
    assert run(media)["verification"] == "playback_unverified"
    assert posted(media) == ["open"]


def test_autoplay_progress_does_not_send_pause(media):
    media.trees = [
        tree("雾.mov", "Pause", "00:04 / 02:00"),
        tree("雾.mov", "Pause", "00:05 / 02:00"),
    ]
    result = run(media, "video")
    assert result["verification"] == "playback_progress_verified"
    assert posted(media) == ["open"]
    assert result["media"]["start"] == 4 and result["media"]["end"] == 5


@pytest.mark.parametrize(
    "frames",
    [
        [tree("别的文件.wav")],
        [tree(bundle="com.apple.Music")],
        [tree(extra=[{"role": "AXWindow", "title": "别的文件.wav", "depth": 1}])],
        [tree(button="播放", extra=[{"role": "AXButton", "enabled": True, "title": "暂停"}])],
        [tree(button="Pause"), tree(button="Pause")],
        [tree(button="Pause"), tree(button="Pause", clock="01:20")],
        [tree(button="Pause"), tree(button="Pause", clock="00:01", pid=77)],
        [tree(button="Pause", clock="00:30"), tree(button="Pause", clock="00:29")],
        [tree(button="Pause", clock=""), tree(button="Pause", clock="")],
    ],
)
def test_unverified_window_or_clock_never_counts_as_playing_or_toggles(media, frames):
    media.trees = list(frames)
    result = run(media)
    assert result["verification"] == "playback_unverified"
    assert "未核实" in result["summary"] and posted(media) == ["open"]
    assert "end" not in result["media"]


def test_posted_input_alone_is_not_playback(media):
    media.trees = [tree(), tree(), tree(button="暂停")]
    result = run(media)
    assert posted(media) == ["open", "play_pause"]
    assert result["verification"] == "playback_unverified"
    assert "未核实" in result["summary"]


@pytest.mark.parametrize(
    "frames, native, reason, receipt",
    [
        ([tree("其他私有窗口.mov")], True, "snapshot_unavailable", "none"),
        ([tree(), tree(pid=42)], True, "evidence_changed", "none"),
        ([tree(button="暂停", clock="")] * 2, True, "clock_missing", "none"),
        ([qt_toggle()] * 2, False, "control_unavailable", "none"),
        ([qt_toggle()] * 3, True, "clock_stalled", "button_pressed"),
        ([qt_toggle(), qt_toggle(), qt_toggle("00:17")], True, "clock_jump", "button_pressed"),
        ([qt_toggle(), qt_toggle(), tree(pid=42)], True, "evidence_changed", "button_pressed"),
        ([qt_toggle(), qt_toggle(), tree("其他私有窗口.mov")], True, "snapshot_unavailable", "button_pressed"),
        ([tree(), tree(), tree(button="暂停")], False, "clock_stalled", "input_posted_effect_unverified"),
    ],
)
def test_unverified_media_reports_only_the_observed_failure_and_input_receipt(
    media, frames, native, reason, receipt
):
    media.native_play = native
    media.trees = list(frames)
    result = run(media)
    assert result["verification"] == "playback_unverified"
    assert result["media"] == {"state": "unverified", "reason": reason, "input_receipt": receipt}
    assert not media.trees
    inputs = {"none": [], "button_pressed": ["play_file"], "input_posted_effect_unverified": ["play_pause"]}
    assert posted(media) == ["open", *inputs[receipt]]
    recent, = media.client.get("/home/media").raise_for_status().json()["recent"]
    assert recent["reason"] == reason and recent["input_receipt"] == receipt
    for sensitive in ["私密标签", "其他私有窗口", "敏感内容", "pid", media.controls[0]["path"]]:
        assert sensitive not in str(result) + str(recent)


def test_video_press_receipt_with_a_stationary_clock_is_not_retried(media):
    media.native_play = True
    media.trees = [tree("雾.mov"), tree("雾.mov"), tree("雾.mov", "暂停")]
    result = run(media, "video")
    assert result["verification"] == "playback_unverified"
    assert result["media"] == {
        "state": "unverified", "reason": "clock_stalled", "input_receipt": "button_pressed",
    }
    assert posted(media) == ["open", "play_file"] and len(media.probes) == 3


def test_open_only_and_explicit_target_are_respected(media):
    result = run(media, action="open", application="Music")
    assert result["verification"] == "foreground_verified" and "未核实" in result["summary"]
    assert media.controls[0]["bundle_id"] == "com.apple.Music"
    assert posted(media) == ["open"] and not media.probes


def test_stop_while_observing_prevents_input(media):
    media.trees = [tree(), tree()]
    media.after_probe = media.home.stop
    result = run(media)
    assert result["status"] == "cancelled" and posted(media) == ["open"]
    assert len(media.probes) == 1


def test_disabled_gui_permissions_and_foreign_source_never_send_input(media):
    media.env["gui"] = False
    assert run(media)["verification"] == "gui_unavailable"
    media.env["gui"] = True
    media.trusted = False
    assert run(media)["verification"] == "accessibility_permission_required"
    media.trusted = True
    media.config["mac_allowed_apps"] = ["Safari"]
    assert run(media)["verification"] == "application_outside_allowlist"
    media.config["mac_allowed_apps"] = ["Music"]
    (foreign,) = media.home._sources("work")
    assert run(media, source=foreign)["verification"] == "home_source_unavailable"
    assert not media.controls and not media.probes


def test_reading_resumes_and_quote_is_resolved_only_from_live_authorized_version(media):
    first = run(media, "read")
    assert first["verification"] == "text_extracted" and first["media"]["start"] == 0
    assert 0 < first["media"]["end"] < first["media"]["total"]
    second = run(media, "read")
    assert second["media"]["start"] == first["media"]["end"]
    assert "窗外" not in str(first) + str(second)
    response = media.client.get("/home/media")
    assert "no-store" in response.headers["Cache-Control"] and "窗外" in response.text
    assert "窗外" not in str(media.home.status()["recent"])
    assert not media.controls and not media.probes
    with media.home.db.tx() as s:
        configure(media.home.db, s, "life", Policy(revision=0, goal="暂停检索", tools=["import"]))
    assert "窗外" not in media.client.get("/home/media").text
    with media.home.db.tx() as s:
        configure(
            media.home.db,
            s,
            "life",
            Policy(revision=1, goal="恢复检索", tools=["import", "search"]),
        )
        home_library.revoke(s, s.get(Record, first["source_ids"][0]))
    assert "窗外" not in media.client.get("/home/media").text
    assert run(media, "read", source=first["source"])["verification"] == "source_revoked"


def test_replaced_reading_starts_from_beginning(media):
    first = run(media, "read")
    Path(media.home.source(first["source"])["path"]).write_text("新的一天有阳光。")
    second = run(media, "read")
    assert second["media"]["start"] == 0 and second["source_ids"] != first["source_ids"]
    body = media.client.get("/home/media").text
    assert "新的一天" in body and "窗外" not in body


def test_source_preference_is_owner_only_and_requires_a_life_item(media):
    home, client = media.home, media.client
    home.storage.save_source("music", "另一首.wav", wav_bytes())
    keys = {source["title"]: key for key, source in home._sources().items()}
    endpoint = "/home/media/" + keys["晨曲"] + "/preference"
    assert client.get("/home/media", headers={"Authorization": "other"}).status_code == 403
    assert (
        client.put(endpoint, json={"score": -1}, headers={"Authorization": "other"}).status_code
        == 403
    )
    assert client.put(endpoint, json={"score": 8}).status_code == 422
    (foreign,) = home._sources("work")
    assert client.put(f"/home/media/{foreign}/preference", json={"score": 1}).status_code == 404
    client.put(endpoint, json={"score": -1}).raise_for_status()
    assert run(media, action="open")["source"] == keys["另一首"]
    assert run(media, action="open", source=keys["晨曲"])["source"] == keys["晨曲"]
    client.put(endpoint, json={"score": 1}).raise_for_status()
    items = client.get("/home/media").json()["items"]
    assert next(item for item in items if item["id"] == keys["晨曲"])["score"] == 1
    home.stop()
    assert client.put(endpoint, json={"score": 0}).status_code == 409
    assert client.get("/home/media").status_code == 409


def test_quicktime_document_identity_and_slider_value_description(media):
    source = next(item for item in media.home._sources().values() if item["kind"] == "music")
    document = Path(source["path"]).resolve().as_uri()
    for point in ("00:03", "00:04"):
        frame = tree(
            "播放器",
            "暂停",
            "",
            extra=[
                {"role": "AXSlider", "depth": 8, "value_description": point + " / 02:00"},
                {"role": "AXSlider", "depth": 7, "value_description": "90%"},
            ],
        )
        frame["nodes"][1].update(document=document, main=True, focused=True)
        media.trees.append(frame)
    result = run(media)
    assert result["verification"] == "playback_progress_verified"
    assert result["media"]["end"] == 4
    assert document not in str(result) and posted(media) == ["open"]


@pytest.mark.parametrize(
    "bad",
    [
        {"document": "file:///different/same-name.wav"},
        {"document": "https://example.org/song.wav"},
        {"main": False},
        {"focused": False},
    ],
)
def test_title_never_overrides_a_mismatched_document_or_window(media, bad):
    frame = tree()
    frame["nodes"][1].update(bad)
    media.trees = [frame, frame, tree(button="暂停", clock="00:01")]
    result = run(media)
    assert result["verification"] == "playback_unverified"
    assert posted(media) == ["open"]


def test_player_choices_match_mac_grants_and_no_other_apps_are_probed(media):
    media.config["mac_allowed_apps"] = ["WeChat", "com.apple.QuickTimePlayerX", "Music"]
    players = media.client.get("/home/media").json()["players"]
    assert players == {"music": ["QuickTime Player", "Music"], "video": ["QuickTime Player"]}
    assert run(media, application="WeChat")["verification"] == "application_outside_allowlist"
    assert not media.controls and not media.probes


def test_file_replaced_between_probes_never_sends_play(media):
    media.trees = [tree(), tree(), tree(button="暂停", clock="00:01")]
    media.after_probe = lambda: Path(media.controls[0]["path"]).write_bytes(b"another file")
    assert run(media)["verification"] == "home_source_unavailable"
    assert posted(media) == ["open"]


def test_separate_duration_and_elapsed_labels_are_verified_as_a_pair(media):
    duration = {"role": "AXStaticText", "value": "04:00"}
    media.trees = [
        tree(button="暂停", clock="00:02", extra=[duration]),
        tree(button="暂停", clock="00:03", extra=[duration]),
    ]
    assert run(media)["verification"] == "playback_progress_verified"
    assert posted(media) == ["open"]


def test_same_name_in_different_folders_needs_exact_window_document(media):
    path = media.home.storage.root / "音乐" / "另一张专辑"
    path.mkdir()
    (path / "晨曲.wav").write_bytes(wav_bytes())
    media.trees = [tree(), tree(), tree(button="暂停", clock="00:01")]
    result = run(media)
    assert posted(media) == ["open"]
    assert result["verification"] == "playback_unverified"


def test_source_withdrawn_after_open_never_triggers_play(media):
    key = next(k for k, v in media.home._sources().items() if v["kind"] == "music")
    with media.home.db.tx() as s:
        source = home_library.put(media.home.db, s, "晨曲", "晨曲测试", source_key=key)

    def withdraw():
        media.after_probe = None
        with media.home.db.tx() as s:
            home_library.revoke(s, s.get(Record, source["id"]))

    media.after_probe = withdraw
    media.trees = [tree(), tree(), tree(button="暂停", clock="00:01")]
    assert run(media)["verification"] == "source_revoked"
    assert posted(media) == ["open"]


def test_automatic_play_yields_to_owner_return_and_never_retries(media, monkeypatch):
    from tests.test_home import NOON

    cfg = media.home.status()["preferences"]
    media.home.configure_home(
        HomePreferences(**{**cfg, "activities": ["music"], "local_choice": False})
    )
    monkeypatch.setattr("fairy.home.desktop_idle", lambda: True)
    monkeypatch.setattr("fairy.home_media.desktop_idle", lambda: not media.probes)
    media.trees = [tree(), tree()]
    result = media.home.run(current=NOON)
    assert result["status"] == "cancelled" and posted(media) == ["open"]


def test_bookmark_survives_other_activity_history_rotating_out(media):
    first = run(media, "read")
    with media.home.db.tx() as s:
        for _ in range(100):
            media.home.db.add(s, "owner", "home_activity", {"activity": "game"}, "completed")
    result = run(media, "read", source=first["source"])
    assert result["media"]["start"] == first["media"]["end"]


def test_read_revalidates_private_copy_after_extraction(media, monkeypatch):
    original = home_library.extract_source

    def replace_source(storage, source):
        result = original(storage, source)
        Path(source["path"]).write_text("新文件")
        return result

    monkeypatch.setattr(home_library, "extract_source", replace_source)
    assert run(media, "read")["verification"] == "home_source_unavailable"
    assert media.home.status()["knowledge"] == []


def test_v2_receipt_replay_and_live_review_are_owner_only(owner_app):
    from tests.test_home import action, setup

    app, client = owner_app
    setup(client, activities=["read"])
    app.state.home.storage.save_source("read", "潮汐记录.txt", "北部港湾今天有两次涨潮。".encode())
    first = action(client, activity="read").raise_for_status().json()
    assert action(client, activity="read").json()["id"] == first["id"]
    review = client.get("/v2/home/media").raise_for_status().json()["recent"]
    assert len(review) == 1 and review[0]["location"] == "正文 · 字符 1"
    assert review[0]["quote"] == "北部港湾今天有两次涨潮。"
    device = (
        client.post(
            "/v2/devices", json={"name": "guest"}, headers={"Idempotency-Key": "pair-media"}
        )
        .raise_for_status()
        .json()
    )
    headers = {"Authorization": "Bearer " + device["token"]}
    assert client.get("/v2/home/media", headers=headers).status_code == 403
    path = "/v2/home/media/" + first["source"] + "/preference"
    assert client.put(path, json={"score": 1}, headers=headers).status_code == 403
