"""Exercise the complete owner API without contacting a video site."""

import json

import pytest
from fairy import home, home_feed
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
