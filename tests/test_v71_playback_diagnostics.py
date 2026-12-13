"""QuickTime playback checks with synthetic AX frames and a virtual clock."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from fairy import home_media
from fastapi import HTTPException

QT = "com.apple.QuickTimePlayerX"
CLIP = Path("/fake/clip.mov")
PROBES = ["open", "observe", "ax_tree", "observe", "ax_tree"]


def frame(elapsed="00:04", slider="00:10"):
    return {
        "bundle_id": QT,
        "pid": 42,
        "nodes": [
            {"role": "AXWindow", "title": CLIP.name},
            {"role": "AXCheckBox", "description": "Play/Pause", "enabled": True},
            {"role": "AXStaticText", "description": "Elapsed Time", "value": elapsed},
            {"role": "AXStaticText", "description": "Duration", "value": "01:00"},
            {"role": "AXSlider", "value_description": slider},
        ],
    }


@pytest.fixture
def playback(monkeypatch):
    events = []
    now = 0.0

    def sleep(seconds):
        nonlocal now
        now += seconds

    monkeypatch.setattr(home_media, "sleep", sleep)
    monkeypatch.setattr(home_media, "monotonic", lambda: now)

    def play(*frames, unsafe=None, revoke_at=None):
        trees = iter(frames)
        request = SimpleNamespace(activity="video", action="start", application="QuickTime Player")

        def perform(kind, action, **kwargs):
            events.append(action)
            if action == "play_file":
                assert kwargs["path"] == str(CLIP) and kwargs["expected_pid"] == 42
            if (action, events.count(action)) == unsafe:
                raise HTTPException(409, "unsafe_focus")
            return {"application": request.application, "bundle_id": QT}

        def ax_tree(bundle):
            events.append("ax_tree")
            assert bundle == QT
            return next(trees)

        def live(*, before_input=False):
            if before_input and events == revoke_at:
                raise HTTPException(409, "source_revoked")

        desktop = SimpleNamespace(perform=perform, bridge=SimpleNamespace(ax_tree=ax_tree))
        return home_media._play(
            desktop, request, "clip", {"path": str(CLIP)}, live, title_unique=True, native_play=True
        )

    return play, events


@pytest.mark.parametrize(
    "unsafe, expected",
    [
        (("observe", 1), ["open", "observe"]),
        (("observe", 2), ["open", "observe", "ax_tree", "observe"]),
        (("play_file", 1), PROBES + ["play_file"]),
        (("observe", 3), PROBES + ["play_file", "observe"]),
    ],
)
def test_unsafe_focus_aborts_without_retry(playback, unsafe, expected):
    play, events = playback
    with pytest.raises(HTTPException) as exc:
        play(frame(), frame(), unsafe=unsafe)
    assert (exc.value.status_code, exc.value.detail) == (409, "unsafe_focus")
    assert events == expected


def test_slider_motion_alone_cannot_verify_progress(playback):
    play, events = playback
    frames = [frame(slider=value) for value in ("00:10", "00:11", "00:12")]
    for tree in frames:
        assert home_media._snapshot(tree, QT, CLIP, title_unique=True) == (42, "toggle", 4, 60)
    result = play(*frames)
    assert result["verification"] == "playback_unverified"
    assert type(result["media"]) is dict
    assert result["media"] == {
        "state": "unverified",
        "reason": "clock_stalled",
        "input_receipt": "button_pressed",
    }
    assert events == PROBES + ["play_file", "observe", "ax_tree"]


def test_elapsed_proves_autoplay_without_input(playback):
    play, events = playback
    result = play(frame(), frame(elapsed="00:05"))
    assert result["verification"] == "playback_progress_verified"
    assert result["media"] == {"state": "progress", "start": 4, "end": 5}
    assert events == PROBES


@pytest.mark.parametrize("revoke_at", [[], PROBES], ids=["before_open", "before_play_file"])
def test_revocation_stops_input(playback, revoke_at):
    play, events = playback
    with pytest.raises(HTTPException) as exc:
        play(frame(), frame(), revoke_at=revoke_at)
    assert (exc.value.status_code, exc.value.detail) == (409, "source_revoked")
    assert events == revoke_at
