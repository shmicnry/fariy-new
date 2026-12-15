"""Strict local visual summaries. Fake helper only, no screen or mic."""
import json
import pytest
from fastapi import HTTPException

from tests.test_feed_bridge import bridge


def scene(**overrides):
    return {**dict(text_density="moderate", regions=["top", "middle"], controls=["pause", "next"],
                   playback="playing_hint", game="unknown"), **overrides}


def test_visual_read_pins_the_same_window_and_only_exports_safe_state(bridge):
    token = "51:308"
    bridge.replies = [dict(window_token=token, visual_state=scene(), observation="") for _ in range(2)]
    for _ in range(2):
        result = bridge.desktop.perform("douyin", "scan", application="Safari", visual=True)
        assert result["visual_state"] == scene()
        assert token not in json.dumps(result) and "secret" not in json.dumps(result)
    assert bridge.calls[0]["visual_state"] is True
    assert "expected_window" not in bridge.calls[0] and bridge.calls[1]["expected_window"] == token
    bridge.replies.append(dict(window_token="51:309", visual_state=scene(), observation=""))
    with pytest.raises(HTTPException, match="document_mismatch"):
        bridge.desktop.perform("douyin", "scan", application="Safari", visual=True)


@pytest.mark.parametrize("bad", [None, True, scene(controls=['secret']), scene(controls=["pause","pause"]),
                                  scene(regions=['bottom','top']), scene(controls=[{}]), scene(foo='private'),
                                  scene(text_density=0), scene(game="won"), scene(playback="playing"),
                                  scene(controls=["play"], playback="playing_hint")])
def test_reject_untrusted_fields_or_inconsistent_app_evidence(bridge, bad):
    bridge.replies = [dict(window_token="1:2", visual_state=bad, observation="")]
    with pytest.raises(HTTPException, match="mac_home_invalid_output"):
        bridge.desktop.perform("douyin", "scan", application="Safari", visual=True)


def test_visual_read_rejects_arbitrary_windows_and_never_degrades_to_regular_scan(bridge):
    for kind, app in (("desktop", "Safari"), ("desktop", "WeChat"), ("game", "Safari")):
        with pytest.raises(HTTPException):
            bridge.desktop.perform(kind, "scan", application=app, visual=True)
    assert not bridge.calls
    bridge.replies = [dict(window_token="5:4")]
    with pytest.raises(HTTPException, match="mac_home_invalid_output"):
        bridge.desktop.perform("douyin", "scan", application="Safari", visual=True)
    assert len(bridge.calls) == 1


@pytest.mark.parametrize("state", [scene(controls=["pause", "keypad"]), scene(controls=["play","pause"]),
                                  scene(regions=[]), scene(text_density="none")])
def test_contradictory_vision_is_never_evidence(bridge, state):
    bridge.replies = [dict(window_token="1:2", visual_state=state, observation="")]
    with pytest.raises(HTTPException, match="mac_home_invalid_output"):
        bridge.desktop.perform("douyin", "scan", application="Safari", visual=True)


def test_calculator_only_accepts_button_evidence(bridge):
    bridge.desktop.bridge._config()["mac_allowed_apps"].append("Calculator")
    data = scene(controls=["keypad"], regions=[], text_density="none", playback="unknown")
    frame = dict(window_token="1:3", visual_state=data, observation="", verification="calculator_controls_observed")
    for invalid in [dict(frame, verification="window_ocr_observed"),
                    dict(frame, visual_state=dict(data, text_density="dense", regions=["middle"])),
                    dict(frame, visual_state=dict(data, controls=[]))]:
        bridge.replies = [invalid]
        with pytest.raises(HTTPException, match="mac_home_invalid_output"):
            bridge.desktop.perform("desktop", "scan", application="Calculator", visual=True)


def test_textless_board_only_evidences_the_chess_window():
    from fairy import desktop_vision
    state = scene(controls=["board"], text_density="none", regions=[], playback="unknown")
    assert desktop_vision.validate(state, "game")["game"] == "unknown"
    assert "棋盘格" in desktop_vision.summary(state, 2, True)["summary"]
    for activity in ("desktop", "douyin"):
        with pytest.raises(HTTPException, match="mac_home_invalid_output"):
            desktop_vision.validate(state, activity)
