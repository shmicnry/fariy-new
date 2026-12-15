"""Exercise the complete owner API without contacting a video site."""

import json

import pytest
from fastapi import HTTPException
from fairy import home, home_feed
from fairy.home_policy import Action
from fairy.service import fail

from tests.test_home import NOON, action, setup


@pytest.fixture
def browser(owner_app, monkeypatch):
    app, client = owner_app
    setup(client, autonomous=True, activities=["douyin"], desktop_enabled=True)
    monkeypatch.setattr(home, "desktop_idle", lambda: True)
    monkeypatch.setattr(home_feed, "sleep", lambda n: None)
    monkeypatch.setattr(
        home, "resources", lambda *_: {"gui": True, "memory_mib": 4096, "free_mib": 1024}
    )
    monkeypatch.setattr(
        home.MacBridge,
        "status",
        lambda _: {
            "home_actions": True,
            "desktop_guard": True,
            "feed_evidence": True,
            "accessibility_permission": True,
            "execute_action_available": True,
        },
    )
    calls = []
    pages = ["123", "456", "789"]

    def perform(_, kind, step, **kwargs):
        calls.append((step, kwargs))
        assert kind == "douyin"
        if step == "next":
            assert kwargs["post_id"] == pages[0]
            if len(pages) > 1:
                pages.pop(0)
        if pages[0] == "login":
            fail(409, "login_required")
        return {
            "application": "Safari",
            "post_id": pages[0],
            "observation": "private details",
            "verification": "foreground_observed" if step == "observe" else "foreground_verified",
        }

    monkeypatch.setattr(home.HomeDesktop, "perform", perform)
    return app, client, calls, pages


def browse(client, **kw):
    return action(client, activity="douyin", action="browse", **kw)


def test_browse_rechecks_each_transition_and_replays_once(browser):
    _, client, calls, _ = browser
    result = browse(client, post_id="123", count=3).raise_for_status().json()
    assert result["verification"] == "feed_verified"
    assert result["post_ids"] == ["123", "456", "789"]
    assert "private details" not in json.dumps(result)
    assert calls[0][1]["post_id"] == "123"
    assert browse(client, post_id="123", count=3).json()["id"] == result["id"]
    assert browse(client, count=2).status_code == 409
    assert sum(step == "next" for step, _ in calls) == 2
    assert all(v["application"] == "Safari" for _, v in calls[1:])


@pytest.mark.parametrize(
    ("items", "keys", "seen"),
    [
        ([""], 0, []),
        (["123"], 1, ["123"]),
        (["123", "456", "123"], 2, ["123", "456"]),
    ],
)
def test_unknown_or_repeated_post_never_triggers_blind_scroll(browser, items, keys, seen):
    _, client, calls, pages = browser
    pages[:] = items
    result = browse(client, count=4).raise_for_status().json()
    assert result["verification"] == "feed_unverified"
    assert result["post_ids"] == seen
    assert sum(step == "next" for step, _ in calls) == keys


def test_no_target_substitution_or_login_bypass(browser):
    _, client, calls, pages = browser
    assert browse(client, post_id="451").json()["verification"] == "document_mismatch"
    pages[:] = ["login"]
    assert browse(client, key="login").json()["verification"] == "login_required"
    assert not any(step == "next" for step, _ in calls)


def test_automatic_feed_stops_when_owner_takes_over(browser, monkeypatch):
    app, _, calls, _ = browser
    monkeypatch.setattr(home, "desktop_idle", lambda: len(calls) < 2)
    assert app.state.home.tick(NOON)["status"] == "cancelled"
    assert not any(step == "next" for step, _ in calls)


def test_owner_takeover_during_destination_verification_stops_observing(browser, monkeypatch):
    app, _, calls, _ = browser
    monkeypatch.setattr(home, "desktop_idle", lambda: len(calls) < 5)
    result = app.state.home.tick(NOON)
    assert result["status"] == "cancelled" and "post_ids" not in result
    assert [step for step, _ in calls] == ["open", "observe", "observe", "next", "observe"]


def test_automatic_browse_is_bounded_and_validates(browser):
    app, client, calls, _ = browser
    for args in (
        {"post_id": "#bad"},
        {"post_id": "1" * 33},
        {"count": True},
        {"count": 0},
        {"count": 6},
    ):
        assert browse(client, **args).status_code == 422
    assert action(client, activity="game", action="browse").status_code == 422
    assert action(client, activity="douyin", action="next", post_id="12").status_code == 422
    assert not calls
    assert app.state.home.tick(NOON)["post_ids"] == ["123", "456"]
    assert sum(step == "next" for step, _ in calls) == 1


def test_dashboard_counts_only_autonomous_activity_on_local_day(browser):
    from datetime import UTC, datetime

    app, client, _, _ = browser
    assert client.get("/v2/home/status").json()["day"]["used"] == 0
    browse(client).raise_for_status()
    with app.state.db.tx() as s:
        for instant in (datetime.now(UTC).isoformat(), "2020-01-01T00:00:00+00:00"):
            app.state.db.add(
                s, "owner", "home_activity", {"autonomous": True, "activity": "game"}, "completed"
            ).created_at = instant
    day = client.get("/v2/home/status").json()["day"]
    assert day["used"] == 1 and day["remaining"] == 5 and isinstance(day["quiet"], bool)


def test_owner_can_interrupt_during_the_dwell(browser, monkeypatch):
    app, client, calls, _ = browser
    waits = []
    monkeypatch.setattr(home_feed, "sleep", waits.append)
    monkeypatch.setattr(home, "desktop_idle", lambda: not waits)
    assert app.state.home.tick(NOON)["status"] == "cancelled"
    assert [step for step, _ in calls] == ["open", "observe"]
    assert 0 < sum(waits) <= 0.5
    assert not client.get("/v2/home/status").json()["help"]


class ScriptedFeed:
    """IDs or bridge errors in order, with no real application or browser."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []
        self.bind_window = True

    def perform(self, activity, action, **kwargs):
        assert activity == "douyin" and kwargs["application"] == "Safari"
        self.calls.append(action)
        reply = self.responses.pop(0)
        if reply == "other_app":
            return {"application": "Google Chrome"}
        if not reply.isdigit():
            fail(409, reply)
        if action == "next":
            assert kwargs["post_id"] == "123"
            kwargs["_transition_hint"](reply)
        return {"application": "Safari", "post_id": reply, "verification": "foreground_observed"}


@pytest.fixture
def play(monkeypatch):
    monkeypatch.setattr(home_feed, "sleep", lambda _: None)
    request = Action(activity="douyin", action="browse", application="Safari", count=2)

    def run(desktop, check=lambda: None, **kwargs):
        return home_feed.browse(desktop, request, check, autonomous=True, **kwargs)

    return run


def test_recovery_discards_earlier_evidence_and_never_resends_next(play):
    feed = ScriptedFeed("123", "123", "123", "456", "456", "focus_mismatch", "456", "456")
    progress = []
    result = play(feed, progress=lambda *state: progress.append(state))
    assert result["post_ids"] == ["123", "456"] and result["verification"] == "feed_verified"
    assert feed.calls == ["open", "observe", "observe", "next"] + ["observe"] * 4
    assert progress[0] == ("opening", 0, 2)
    assert ("observing", 0, 2) in progress and ("waiting", 1, 2) in progress
    assert ("advancing", 1, 2) in progress and ("recovering", 1, 2) in progress
    assert progress[-1] == ("verifying", 2, 2)


def test_recovered_page_must_match_and_be_stable_before_the_first_key(play):
    feed = ScriptedFeed("123", "123", "focus_mismatch", "123", "123", "456", "456", "456")
    assert play(feed)["verification"] == "feed_verified"
    assert feed.calls == ["open"] + ["observe"] * 4 + ["next", "observe", "observe"]


@pytest.mark.parametrize("binding", [False, None, 1])
def test_unbound_bridge_stops_on_first_focus_loss_even_on_the_same_post(play, binding):
    feed = ScriptedFeed("123", "123", "focus_mismatch", "123", "123", "456", "456", "456")
    if binding is None:
        del feed.bind_window
    else:
        feed.bind_window = binding
    with pytest.raises(HTTPException) as exc:
        play(feed)
    assert exc.value.detail == "focus_mismatch"
    assert feed.calls == ["open", "observe", "observe"]


def test_unbound_bridge_still_verifies_an_uninterrupted_transition(play):
    feed = ScriptedFeed("123", "123", "123", "456", "456", "456")
    feed.bind_window = False
    assert play(feed)["verification"] == "feed_verified"
    assert feed.calls == ["open", "observe", "observe", "next", "observe", "observe"]


@pytest.mark.parametrize("samples", [
    ("123", "focus_mismatch", "987"),
    ("123", "123", "focus_mismatch", "987"),
    ("123", "123", "focus_mismatch", "123", "987"),
])
def test_page_substitution_during_recovery_never_sends_a_key(play, samples):
    feed = ScriptedFeed(*samples)
    assert play(feed)["verification"] == "feed_unverified"
    assert "next" not in feed.calls and feed.calls.count("open") == 1


def test_focus_change_invalidates_both_samples_even_without_a_native_hint(play):
    feed = ScriptedFeed("123", "123", "123", "123", "456", "focus_mismatch", "456", "987")
    result = play(feed)
    assert not feed.responses and result["post_ids"] == ["123"]
    assert result["verification"] == "feed_unverified" and feed.calls.count("next") == 1


@pytest.mark.parametrize("before", [(), ("456",)])
def test_no_matching_identity_after_next_cannot_be_replaced_by_a_new_page(play, before):
    feed = ScriptedFeed("123", "123", "123", "123", *before, "focus_mismatch", "987")
    result = play(feed)
    assert not feed.responses and result["post_ids"] == ["123"]
    assert result["verification"] == "feed_unverified" and feed.calls.count("next") == 1


@pytest.mark.parametrize("replies,code", [
    (("focus_mismatch",), "focus_mismatch"),  # open
    (("123", "123", "123", "focus_mismatch"), "focus_mismatch"),  # next
    (("123", "focus_mismatch", "other_app"), "focus_mismatch"),
    (("123", "focus_mismatch", "login_required"), "login_required"),
    (("123", "focus_mismatch", "unsafe_focus"), "unsafe_focus"),
    (("123", "focus_mismatch", "document_mismatch"), "document_mismatch"),
    (("123", "focus_mismatch", "focus_mismatch", "focus_mismatch"), "focus_mismatch"),
])
def test_only_transient_observation_mismatches_are_retryable(play, replies, code):
    feed = ScriptedFeed(*replies)
    with pytest.raises(HTTPException) as exc:
        play(feed)
    assert exc.value.detail == code and not feed.responses
    assert feed.calls.count("open") == 1 and feed.calls.count("next") <= 1


@pytest.mark.parametrize("loss_count", [1, 3])
def test_takeover_during_recovery_takes_priority_over_focus_diagnostics(play, loss_count):
    feed = ScriptedFeed("123", *(["focus_mismatch"] * loss_count))

    def check():
        if not feed.responses:
            fail(409, "home_stopped")

    with pytest.raises(HTTPException) as exc:
        play(feed, check)
    assert exc.value.detail == "home_stopped" and feed.calls == ["open"] + ["observe"] * loss_count
