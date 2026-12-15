"""Real chat + worker using the JSON transport fake, no live desktop."""
import json

import pytest

from fairy import home, home_tasks
from tests.test_chat_todos import send
from tests.test_desktop_chat import tasks
from tests.test_desktop_control import control, status
from tests.test_desktop_vision import scene
from tests.test_feed_bridge import bridge
from tests.test_home import setup
from tests.test_home_requests import inbox, respond

PAIR = "在 Mac 上先打开计算器，再打开预览"
VISUAL = "在后端 Mac 上先打开抖音，然后观察抖音画面，最后打开预览"


@pytest.fixture
def desk(owner_app, bridge, monkeypatch):
    app, c = owner_app
    allowed = ["Calculator", "Safari", "Preview", "Chess"]
    setup(c, activities=["desktop", "game", "douyin"], desktop_enabled=True)
    app.state.home.configure(0, {"mac_execute": True, "mac_allowed_apps": allowed})
    monkeypatch.setattr(home.MacBridge, "_config", lambda _: dict(mac_execute=True, mac_allowed_apps=allowed))
    bridge.status = dict(home_actions=True, desktop_guard=True, desktop_prepare=True, desktop_vision=True, execute_action_available=True,
                         accessibility_permission=True, screen_recording_permission=True)
    monkeypatch.setattr(home.MacBridge, "status", lambda _: bridge.status)
    monkeypatch.setattr(home_tasks, "desktop_idle", lambda: True)
    monkeypatch.setattr(home, "desktop_idle", lambda: True)
    monkeypatch.setattr("time.sleep", lambda _: None)
    return app, c, bridge


def approve(c):
    card, = [item for item in inbox(c)["items"] if item["status"] == "pending"]
    assert not any(a["choice"] == "allow_always" for a in card["actions"])
    respond(c, card, "allow_once").raise_for_status()


def read(**overrides):
    return dict(window_token="5:67", visual_state=scene(**overrides), observation="", idle_guarded=True)


def ok():
    return {"idle_guarded": True}


def test_single_explicit_approval_lists_every_step_and_dispatches_once(desk):
    app, c, helper = desk
    turn = send(c, PAIR, "plan")
    assert "确认" in turn["reply"]
    assert send(c, PAIR, "plan")["id"] == turn["id"]
    ticket, = inbox(c)["items"]
    assert "计算器" in ticket["detail"] and "预览" in ticket["detail"]
    assert respond(c, ticket, "allow_always").status_code >= 400
    task, = tasks(c)
    assert c.post("/v2/home/tasks/" + task["id"] + "/approve", json={"revision": task["revision"]}).status_code == 409
    assert home_tasks.tick(app.state.home) is None and not helper.calls
    assert status(c)["plan"]["status"] == "awaiting_approval"
    approve(c)
    helper.replies = [ok(), ok()]
    result = home_tasks.tick(app.state.home)
    assert result["status"] == "completed"
    assert not home_tasks.tick(app.state.home)
    assert [call["bundle_id"] for call in helper.calls] == ["com.apple.calculator", "com.apple.Preview"]
    assert all(call["require_idle"] for call in helper.calls)
    assert status(c)["plan"]["completed"] == 2


def test_visual_confirmation_requires_two_fresh_equal_samples_before_advancing(desk):
    app, c, helper = desk
    send(c, VISUAL)
    card, = inbox(c)["items"]
    assert "窗口" in card["detail"] and "抖音" in card["detail"] and "预览" in card["detail"]
    approve(c)
    helper.replies = [ok(), read(text_density="dense"), read(), read(), ok()]
    assert home_tasks.tick(app.state.home)["status"] == "completed"
    assert [r["action"] for r in helper.calls] == ["open", "scan", "scan", "scan", "open"]
    assert helper.calls[3]["expected_window"] == "5:67"
    info = status(c)
    assert info["vision"]["samples"] == 3 and info["vision"]["stable"]
    assert "可能正在播放" in info["vision"]["summary"]
    assert "可能正在播放" in send(c, "Mac 操作进度")["reply"]
    assert "5:67" not in json.dumps(info) + c.get("/v2/home/status").text


def test_unstable_visual_stops_without_replay(desk):
    app, c, helper = desk
    send(c, VISUAL)
    approve(c)
    helper.replies = [ok(), read(), read(text_density="dense"), read()]
    result = home_tasks.tick(app.state.home)
    assert result["status"] == "blocked"
    assert status(c)["vision"]["stable"] is False
    assert status(c)["plan"]["completed"] == 1
    assert "可能正在播放" not in status(c)["vision"]["summary"]
    assert c.post("/v2/home/tasks/" + result["id"] + "/recheck", json={"revision": result["revision"]}).status_code == 409
    assert not home_tasks.tick(app.state.home)
    assert len(helper.calls) == 4


@pytest.mark.parametrize("flag", ["desktop_guard", "desktop_vision", "screen_recording_permission"])
def test_preflight_rejects_unavailable_late_steps_before_any_input(desk, flag):
    app, c, helper = desk
    send(c, VISUAL)
    approve(c)
    helper.status[flag] = False
    assert home_tasks.tick(app.state.home)["status"] == "blocked"
    assert not helper.calls


def test_prepare_skips_active_app_and_opens_once_only_on_a_confirmed_miss(desk):
    app, c, helper = desk
    send(c, "帮我在后端 Mac 准备好计算器和预览")
    approve(c)
    helper.replies = [ok(), "application_not_running", ok(), ok()]
    assert home_tasks.tick(app.state.home)["status"] == "completed"
    assert [r["action"] for r in helper.calls] == ["observe", "observe", "open", "observe"]


def test_prepare_never_reclaims_focus_from_sensitive_window(desk):
    app, c, helper = desk
    send(c, "在 Mac 上准备好计算器和预览")
    approve(c)
    helper.replies = ["unsafe_focus"]
    assert home_tasks.tick(app.state.home)["status"] == "blocked"
    assert [r["action"] for r in helper.calls] == ["observe"]


@pytest.mark.parametrize("suffix", ["打开微信", "打开终端", "不要打开预览", "打开音乐", "观察 Safari 画面",
                                   "打开预览再打开预览再打开预览再打开计算器再打开预览"])
def test_no_partial_plan_for_invalid_or_unapproved_later_step(desk, suffix):
    _, c, helper = desk
    send(c, "在 Mac 上先打开计算器，再" + suffix)
    assert not tasks(c) and not helper.calls


def test_pause_between_samples_invalidates_and_suppresses_late_result(desk, monkeypatch):
    app, c, helper = desk
    send(c, "在 Mac 上观察抖音画面")
    approve(c)
    helper.replies = [read(), read()]
    from fairy import desktop_plan
    def takeover(_):
        assert status(c)["vision"]["samples"] == 1
        paused = control(c, "pause", 0).raise_for_status().json()
        control(c, "resume", paused["revision"]).raise_for_status()
    monkeypatch.setattr(desktop_plan, "sleep", takeover)
    assert home_tasks.tick(app.state.home)["status"] != "completed"
    assert not status(c).get("vision")
    assert len(helper.calls) == 1


@pytest.mark.parametrize("controls,run_next", [(["pause","next"], True), (["next"], False)])
def test_conditional_launch_uses_only_approved_stable_ax_control(desk, controls, run_next):
    app, c, helper = desk
    send(c, "在 Mac 上观察抖音画面，如果看到暂停按钮就打开预览")
    card, = inbox(c)["items"]
    assert "暂停按钮" in card["detail"] and "预览" in card["detail"]
    approve(c)
    visual = read(controls=controls, playback="playing_hint" if run_next else "unknown")
    helper.replies = [visual, visual, ok()]
    result = home_tasks.tick(app.state.home)
    assert [r["action"] for r in helper.calls] == ["scan", "scan"] + (["open"] if run_next else [])
    assert result["status"] == ("completed" if run_next else "blocked")
    if not run_next:
        assert "条件" in status(c)["summary"]


def test_goal_list_expands_in_order_and_cannot_inherit_permanent_grant(desk):
    app, c, helper = desk
    send(c, "在 Mac 上打开计算器")
    respond(c, inbox(c)["items"][0], "allow_always").raise_for_status()
    helper.replies = [ok()]
    assert home_tasks.tick(app.state.home)["status"] == "completed"
    send(c, "在 Mac 上打开计算器和预览")
    assert tasks(c)[0]["status"] == "awaiting_approval"
    assert len(status(c)["plan"]["steps"]) == 2
    assert not home_tasks.tick(app.state.home)


def test_single_empty_visual_signal_does_not_authorize_a_later_operation(desk):
    app, c, helper = desk
    send(c, VISUAL)
    approve(c)
    empty = read(text_density="none", regions=[], controls=[], playback="unknown")
    helper.replies = [ok(), empty, empty, empty, ok()]
    assert home_tasks.tick(app.state.home)["status"] == "blocked"
    assert [r["action"] for r in helper.calls].count("open") == 1


def test_uncertain_focus_never_causes_relaunch(desk):
    app, c, helper = desk
    send(c, "在Mac上准备好计算器")
    approve(c)
    helper.replies = ["focus_mismatch", ok(), ok()]
    assert home_tasks.tick(app.state.home)["status"] == "blocked"
    assert helper.calls[0]["prepare_probe"] is True
    assert len(helper.calls) == 1


def test_busy_new_plan_cannot_inherit_success_from_previous_plan(desk, monkeypatch):
    app, c, helper = desk
    send(c, PAIR)
    approve(c)
    helper.replies = [ok(), ok()]
    assert home_tasks.tick(app.state.home)["status"] == "completed"
    send(c, PAIR)
    approve(c)
    monkeypatch.setattr(home_tasks, "desktop_idle", lambda: False)
    assert home_tasks.tick(app.state.home)["code"] == "desktop_busy"
    state = status(c)
    assert state["plan"]["completed"] == 0 and "未执行" in state["summary"]
    assert "已完成 2 步" not in state["summary"]


def test_cancel_in_flight_keeps_worker_reserved_and_unknown_result(desk, monkeypatch):
    app, c, helper = desk
    send(c, PAIR)
    approve(c)
    def dispatch(*a, **kw):
        live = tasks(c)[0]
        cancelled = c.post("/v2/home/tasks/" + live["id"] + "/cancel",
                           json={"revision":live["revision"]}).raise_for_status().json()
        assert cancelled["status"] == "running" and status(c)["stage"] == "stopping"
        assert home_tasks.tick(app.state.home) is None
        home.fail(503, "outcome_unknown")
    monkeypatch.setattr(home.HomeDesktop, "perform", dispatch)
    assert home_tasks.tick(app.state.home)["status"] == "unknown"
    assert not home_tasks.tick(app.state.home)


def test_douyin_only_authorization_advertises_window_capability_without_app_names(desk):
    from fairy import capability_center
    app, c, _ = desk
    setup(c, activities=["douyin"], desktop_enabled=True)
    facts = capability_center.snapshot(app.state.db, {}, worker_ready=True)
    assert facts.status["desktop"].available
    assert "窗口" in facts["desktop"] and "Safari" not in facts["desktop"]
    assert "通话" in facts["desktop"] and "接管" in facts["desktop"]


def test_single_plan_visual_receipt_and_no_control_reuse_after_condition(desk):
    app, c, helper = desk
    send(c, "在 Mac 上观察计算器窗口，如果看到数字键盘就打开预览")
    approve(c)
    frame = read(controls=["keypad"], playback="unknown", regions=[], text_density="none")
    frame["verification"] = "calculator_controls_observed"
    helper.replies = [frame, frame, ok()]
    assert home_tasks.tick(app.state.home)["status"] == "completed"
    assert "数字键" in status(c)["vision"]["summary"]
    assert "数字键" not in status(c)["summary"]
    assert helper.calls[-1]["action"] == "open" and "expected_window" not in helper.calls[-1]


def test_plan_rechecks_permissions_just_before_second_action(desk, monkeypatch):
    app, c, helper = desk
    send(c, PAIR)
    approve(c)
    helper.replies = [ok()]
    old = home.HomeDesktop.perform
    def revoke(*args, **kwargs):
        result = old(*args, **kwargs)
        setup(c, activities=["game"], desktop_enabled=False)
        return result
    monkeypatch.setattr(home.HomeDesktop, "perform", revoke)
    assert home_tasks.tick(app.state.home)["status"] != "completed"
    assert len(helper.calls) == 1


def test_prepare_confirmed_not_frontmost_uses_one_launch(desk):
    app, c, helper = desk
    send(c, "在 Mac 上准备好计算器")
    approve(c)
    helper.replies = ["target_not_frontmost", ok(), ok()]
    assert home_tasks.tick(app.state.home)["status"] == "completed"
    assert [r["action"] for r in helper.calls] == ["observe", "open", "observe"]
    assert "prepare_probe" not in helper.calls[-1]
