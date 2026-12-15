"""No GUI access. Exercise real transactions while substituting every native action."""
import json
from unittest.mock import Mock

import pytest
from fastapi import HTTPException

from fairy import home, home_tasks
from fairy.service import fail
from tests.test_home import NOON, action, setup
from tests.test_home_feed import browser
from tests.test_feed_bridge import bridge

API = "/v2/home/desktop"


def control(c, operation, revision):
    return c.post(f"{API}/{operation}", json={"revision": revision})


def status(c):
    response = c.get(API).raise_for_status()
    assert response.headers["Cache-Control"] == "private, no-store"
    return response.json()


def test_owner_takeover_is_independent_reversible_and_revision_fenced(owner_app, monkeypatch):
    app, c = owner_app
    settings = setup(c, desktop_enabled=True, activities=["desktop", "game"])
    perform = Mock(side_effect=AssertionError("no native action"))
    monkeypatch.setattr(home.HomeDesktop, "perform", perform)
    state = status(c)
    assert state == c.get("/v2/home/status").json()["desktop"]
    assert state["enabled"] and not state["paused"] and not state["running"]
    assert control(c, "pause", True).status_code == 422
    paused = control(c, "pause", state["revision"]).raise_for_status().json()
    assert paused["paused"] and paused["revision"] > state["revision"]
    assert control(c, "resume", state["revision"]).status_code == 409
    assert c.get("/v2/home/status").json()["preferences"] == settings
    denied = action(c, key="denied", activity="desktop", application="Calculator", action="open")
    assert denied.status_code == 409 and "desktop_paused" in denied.text
    assert action(c, key="game", activity="game").json()["status"] == "completed"
    assert status(c)["paused"]
    assert not control(c, "resume", paused["revision"]).json()["paused"]
    assert not perform.called


def test_owner_only_and_no_wait_for_chat(owner_app):
    app, c = owner_app
    device = c.post("/v2/devices", json={"name":"paired"}, headers={"Idempotency-Key":"dev"}).json()
    headers = {"Authorization":"Bearer " + device["token"]}
    assert c.get(API, headers=headers).status_code == 403
    for op in ("pause", "resume"):
        assert c.post(f"{API}/{op}", json={"revision":0}, headers=headers).status_code == 403
    app.state.service.start_turn("pending", "pending", owner_chat=True)
    assert control(c, "pause", 0).json()["paused"]


def test_pause_during_browse_does_not_resume_old_work_or_publish_help(browser, monkeypatch):
    app, c, events, _ = browser
    from fairy import home_feed
    observed = []
    def intervene(_delay):
        if observed:
            return
        current = status(c)
        observed.append(current)
        assert current["running"] and current["stage"] == "waiting"
        assert current["completed"] == 1 and current["total"] == 2
        assert "123" not in str(current) and "private" not in str(current)
        paused = control(c, "pause", current["revision"]).json()
        assert paused["paused"]
        assert not control(c, "resume", paused["revision"]).json()["paused"]
    monkeypatch.setattr(home_feed, "sleep", intervene)
    reply = app.state.home.tick(NOON)
    assert observed and reply["status"] == "cancelled"
    assert not status(c)["running"] and not c.get("/v2/home/status").json()["help"]
    assert [evt for evt,_ in events] == ["open","observe"]


def test_pause_suppresses_only_desktop_activity(browser, monkeypatch):
    app, c, events, _ = browser
    setup(c, autonomous=True, desktop_enabled=True, activities=["douyin", "game"], local_choice=False)
    assert control(c, "pause", 0).json()["paused"]
    monkeypatch.setattr(home, "desktop_idle", lambda: pytest.fail("no idle probe needed"))
    result = app.state.home.tick(NOON)
    assert result["activity"] == "game" and not events


def test_takeover_after_a_focus_error_does_not_become_a_help_card(browser, monkeypatch):
    app, c, events, _ = browser
    monkeypatch.setattr(home, "desktop_idle", lambda: not events)
    def changed(*args, **kwargs):
        events.append(True)
        fail(409, "focus_mismatch")
    monkeypatch.setattr(home.HomeDesktop, "perform", changed)
    result = app.state.home.tick(NOON)
    assert result["status"] == "cancelled" and len(events) == 1
    assert not c.get("/v2/home/status").json()["help"]


def test_explicit_native_interruption_is_not_a_failed_permission(browser, monkeypatch):
    app, c, _, _ = browser
    monkeypatch.setattr(home.HomeDesktop, "perform",
                        lambda *a, **kw: fail(409, "desktop_interrupted"))
    result = app.state.home.tick(NOON)
    assert result["status"] == "cancelled" and "让出" in result["summary"]
    assert not c.get("/v2/home/status").json()["help"]


def test_unverified_input_stays_unknown_even_if_user_returns(browser, monkeypatch):
    app, c, events, _ = browser
    def ambiguous(*args, **kwargs):
        events.append(True)
        control(c, "pause", 0).raise_for_status()
        fail(503, "outcome_unknown")
    monkeypatch.setattr(home.HomeDesktop, "perform", ambiguous)
    result = app.state.home.tick(NOON)
    assert result["status"] == "unknown" and len(events) == 1
    assert "核实" in status(c)["summary"] or "生效" in status(c)["summary"]


def test_takeover_invalidates_queued_permissions_but_keeps_non_desktop_tasks(owner_app):
    app, c = owner_app
    setup(c, activities=["game","desktop"], desktop_enabled=True)
    from tests.test_home_consent import add, answer
    service = app.state.home
    granted = answer(service, add(service), "allow_once")
    waiting = add(service)
    local = add(service, activity="game", action="start", application="")
    paused = control(c, "pause", 0).raise_for_status().json()
    assert c.get("/v2/home/requests").json()["pending_count"] == 0
    assert c.get("/v2/home/tasks/" + local["id"]).json()["status"] == "queued"
    for task in (granted, waiting):
        current = c.get("/v2/home/tasks/" + task["id"]).json()
        assert current["status"] == "paused"
        assert c.post("/v2/home/tasks/" + task["id"] + "/resume",
                      json={"revision":current["revision"]}).status_code == 409
    control(c, "resume", paused["revision"]).raise_for_status()
    assert home_tasks.tick(service)["id"] == local["id"]
    assert home_tasks.tick(service) is None
    fresh = c.post("/v2/home/tasks/" + task["id"] + "/resume",
                   json={"revision":current["revision"]}).json()
    assert fresh["status"] == "awaiting_approval"


def test_takeover_also_prevents_mac_skills_and_ax_reads(owner_app, monkeypatch):
    app, c = owner_app
    setup(c, activities=["desktop"], desktop_enabled=True)
    service = app.state.home
    service.configure(0, {"mac_execute":True, "mac_allowed_apps":["Calculator"]})
    control(c, "pause", 0).raise_for_status()
    bridge = home.MacBridge(service)
    monkeypatch.setattr(bridge, "applications", lambda: pytest.fail("must not discover"))
    monkeypatch.setattr(bridge, "_helper_status", lambda: pytest.fail("must not probe"))
    for fn, target in [(bridge.open_app, "Calculator"),(bridge.ax_tree,"com.apple.calculator")]:
        with pytest.raises(HTTPException, match="desktop_paused"):
            fn(target)


def test_guarded_feed_binds_to_native_window_for_the_entire_session(owner_app, bridge, monkeypatch):
    app, c = owner_app
    setup(c, autonomous=True, activities=["douyin"], desktop_enabled=True)
    monkeypatch.setattr(home, "desktop_idle", lambda: True)
    monkeypatch.setattr(home.MacBridge, "status", lambda _: {
        "desktop_guard":True, "home_actions":True, "accessibility_permission":True,
        "execute_action_available":True, "feed_evidence":True,
    })
    token = "6932:537"
    bridge.replies = [dict(window_token=token, idle_guarded=True, post_id=x)
                      for x in ("1","1","1","2","2","2")]
    result = app.state.home.tick(NOON)
    assert result["status"] == "completed" and result["post_ids"] == ["1","2"]
    assert all(r.get("require_idle") and r.get("bind_window") for r in bridge.calls)
    assert "expected_window" not in bridge.calls[0]
    assert all(r.get("expected_window") == token for r in bridge.calls[1:])
    assert token not in json.dumps(result) + c.get("/v2/home/status").text


@pytest.mark.parametrize("other", ["327:999", "garbage", 0, None, "1:9999999999999"])
def test_changed_or_missing_window_proof_stops_before_next(owner_app, bridge, monkeypatch, other):
    _, c = owner_app
    setup(c, activities=["douyin"], desktop_enabled=True)
    monkeypatch.setattr(home.MacBridge, "status", lambda _: {"desktop_guard":True,"feed_evidence":True})
    bridge.replies = [dict(window_token=x, post_id="1") for x in ("327:521",other)]
    receipt = action(c, activity="douyin", action="browse", count=2).json()
    assert receipt["status"] in ("unknown","blocked")
    assert [r["action"] for r in bridge.calls] == ["open","observe"]


def test_browser_returns_after_owner_changed_tabs_without_receipt(owner_app, bridge, monkeypatch):
    app, c = owner_app
    setup(c, activities=["douyin"], desktop_enabled=True, autonomous=True)
    monkeypatch.setattr(home, "desktop_idle", lambda: True)
    monkeypatch.setattr(home.MacBridge, "status", lambda _: {
        "desktop_guard":True, "home_actions":True, "accessibility_permission":True,
        "execute_action_available":True, "feed_evidence":True,
    })
    bridge.replies = [dict(window_token="111:13", post_id="7", idle_guarded=False)]
    result = app.state.home.tick(NOON)
    assert result["verification"] == "mac_home_invalid_output"
    assert [r["action"] for r in bridge.calls] == ["open"]


def test_takeover_after_worker_claim_invalidates_even_on_immediate_resume(owner_app, monkeypatch):
    from tests.test_home_consent import add, answer

    app, c = owner_app
    setup(c, activities=["desktop"], desktop_enabled=True)
    service = app.state.home
    task = answer(service, add(service), "allow_once")

    def handoff():
        paused = control(c, "pause", 0).raise_for_status().json()
        control(c, "resume", paused["revision"]).raise_for_status()
        return True

    monkeypatch.setattr(home_tasks, "desktop_idle", handoff)
    monkeypatch.setattr(service, "_perform", lambda *a: pytest.fail("stale task dispatched"))
    result = home_tasks.tick(service)
    assert result["id"] == task["id"] and result["status"] == "paused"
    assert result["code"] == "desktop_paused"
    assert not service.status()["recent"]
    assert home_tasks.tick(service) is None


def test_pause_while_model_picks_activity_discards_old_desktop_choice(browser, monkeypatch):
    app, c, events, _ = browser

    def prefer(*args):
        paused = control(c, "pause", 0).raise_for_status().json()
        control(c, "resume", paused["revision"]).raise_for_status()
    monkeypatch.setattr(home.home_intent, "prefer", prefer)
    assert app.state.home.run(current=NOON) is None and not events


def test_takeover_during_read_only_check_discards_late_result(owner_app, monkeypatch):
    from fairy import home_request_checks
    from tests.test_home_requests import issue, respond, inbox
    app, c = owner_app
    setup(c, desktop_enabled=True, activities=["douyin"])
    card = issue(app, c, "focus_mismatch")
    def intervene(*args):
        paused = control(c, "pause", 0).raise_for_status().json()
        control(c, "resume", paused["revision"]).raise_for_status()
        return True
    monkeypatch.setattr(home_request_checks, "probe", intervene)
    assert respond(c, card, "check").status_code == 409
    assert inbox(c)["pending_count"] == 1


def test_unverified_feed_progress_never_claims_a_successful_view(browser):
    app, c, _, pages = browser
    pages[:] = ["123"]
    result = app.state.home.tick(NOON)
    assert result["verification"] == "feed_unverified"
    progress = status(c)
    assert "未" in progress["summary"] and "123" not in str(progress)


def test_unacknowledged_stale_activity_does_not_show_perpetual_progress(owner_app):
    from datetime import UTC, datetime, timedelta
    app, c = owner_app
    setup(c, desktop_enabled=True, activities=["desktop"])
    with app.state.db.tx() as s:
        app.state.db.add(s, "owner", "home_activity", dict(
            activity="desktop", desktop_revision=0, desktop_stage="acting",
            desktop_started_at=(datetime.now(UTC) - timedelta(minutes=11)).isoformat()
        ), "running")
    state = status(c)
    assert not state["running"] and state["stage"] == "unknown" and "待核实" in state["summary"]
