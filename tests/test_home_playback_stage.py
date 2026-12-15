"""QuickTime focus failures through HomeService and the simulated Mac bridge."""

import pytest
from fairy import home_desktop
from fairy.home_policy import help_text
from fastapi import HTTPException

from tests import test_home_media
from tests.test_home_media import qt_toggle, run, tree

media = test_home_media.media


def reject(media, monkeypatch, step, code="unsafe_focus", *, cancel=False):
    bridge = home_desktop.run_bridge

    def fake(*args, **kwargs):
        result = bridge(*args, **kwargs)
        if len(media.controls) == step:
            if cancel:
                media.home.stop()
            result.returncode = 1
            result.stderr = f"private bridge diagnostic\n{code}"
        return result

    monkeypatch.setattr(home_desktop, "run_bridge", fake)


@pytest.mark.parametrize("activity", ["music", "video"])
@pytest.mark.parametrize(
    "stage, actions, probes",
    [
        ("initial_observe", ["open", "observe"], 0),
        ("pre_play_observe", ["open", "observe", "observe"], 1),
        ("play_file", ["open", "observe", "observe", "play_file"], 2),
        ("post_play_observe", ["open", "observe", "observe", "play_file", "observe"], 2),
    ],
)
def test_quicktime_focus_stops_at_exact_stage(media, monkeypatch, activity, stage, actions, probes):
    media.native_play = True
    media.trees = [qt_toggle() if activity == "music" else tree("雾.mov") for _ in range(2)]
    reject(media, monkeypatch, len(actions))
    perform = media.home._perform
    errors = []

    def capture(*args):
        try:
            return perform(*args)
        except HTTPException as exc:
            errors.append((exc.status_code, exc.detail))
            raise

    monkeypatch.setattr(media.home, "_perform", capture)
    result = run(media, activity)
    assert errors == [(409, "unsafe_focus")]
    assert [call["action"] for call in media.controls] == actions
    assert len(media.probes) == probes
    assert result["status"] == "blocked"
    assert result["verification"] == "unsafe_focus"
    assert result["playback_stage"] == stage
    assert result["summary"] == help_text(activity, "unsafe_focus")
    assert set(result) == {
        "id", "scope", "kind", "revision", "status", "created_at", "finished_at",
        "activity", "action", "autonomous", "reason", "summary", "verification", "playback_stage",
    }
    status = media.home.status()
    assert status["recent"][0] == result
    assert "playback_stage" not in status["help"][0]


@pytest.mark.parametrize(
    "application, step, code, status",
    [
        ("QuickTime Player", 1, "unsafe_focus", "blocked"),  # open
        ("Music", 2, "unsafe_focus", "blocked"),
        ("QuickTime Player", 4, "unsafe_focus", "blocked"),  # legacy play_pause
        ("QuickTime Player", 2, "focus_mismatch", "blocked"),
        ("QuickTime Player", 2, "outcome_unknown", "unknown"),
    ],
)
def test_no_stage_for_other_actions_players_or_errors(
    media, monkeypatch, application, step, code, status
):
    media.trees = [tree(), tree()]
    reject(media, monkeypatch, step, code)
    result = run(media, application=application)
    assert result["status"] == status
    assert result["verification"] == code
    assert "playback_stage" not in result
    assert len(media.controls) == step


def test_same_detail_with_different_status_does_not_qualify(media, monkeypatch):
    monkeypatch.setitem(home_desktop._ERRORS, "unsafe_focus", 403)
    reject(media, monkeypatch, 2)
    result = run(media)
    assert result["verification"] == "unsafe_focus"
    assert "playback_stage" not in result


def test_cancellation_wins_over_simultaneous_focus_failure(media, monkeypatch):
    media.native_play = True
    media.trees = [qt_toggle()]
    reject(media, monkeypatch, 3, cancel=True)
    result = run(media)
    assert result["status"] == "cancelled"
    assert result["verification"] == "interrupted"
    assert "playback_stage" not in result
    assert [call["action"] for call in media.controls] == ["open", "observe", "observe"]
    assert len(media.probes) == 1


def test_focus_stage_does_not_carry_over_to_unverified_playback(media, monkeypatch):
    media.native_play = True
    reject(media, monkeypatch, 2)
    assert run(media)["playback_stage"] == "initial_observe"
    media.trees = [qt_toggle(), qt_toggle(), qt_toggle()]
    result = run(media)
    assert result["verification"] == "playback_unverified"
    assert "playback_stage" not in result


def test_desktop_progress_tracks_playback_without_exporting_window_content(media):
    from fairy import desktop_control
    stages = []
    def capture():
        with media.home.db.sessions() as s:
            state = desktop_control.snapshot(s)
        assert "晨曲" not in str(state) and "私密" not in str(state)
        stages.append(state["stage"])
    media.after_probe = capture
    media.trees = [tree(), tree(), tree(button="暂停", clock="00:01")]
    result = run(media)
    assert result["verification"] == "playback_progress_verified"
    assert stages == ["observing", "observing", "verifying"]
