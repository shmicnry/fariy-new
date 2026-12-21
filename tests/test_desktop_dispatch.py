"""Read-only status at the seam between task claim and desktop receipt."""
from datetime import UTC, datetime, timedelta

import pytest

from fairy import home, home_tasks
from tests.test_chat_todos import send
from tests.test_desktop_control import control, status
from tests.test_desktop_plan import PAIR, approve, desk, ok
from tests.test_feed_bridge import bridge


def finished_then_planned(desk):
    app, c, helper = desk
    send(c, PAIR)
    approve(c)
    helper.replies = [ok(), ok()]
    assert home_tasks.tick(app.state.home)["status"] == "completed"
    assert status(c)["plan"]["completed"] == 2
    send(c, PAIR)
    return app, c, helper


@pytest.mark.parametrize("another_waiting", [False, True])
def test_claim_without_receipt_is_preparing_not_previous_success_or_next_task(desk, monkeypatch, another_waiting):
    app, c, helper = finished_then_planned(desk)
    approve(c)
    if another_waiting:
        send(c, "在 Mac 上先打开预览，再打开计算器")
    original = home_tasks._step
    observed = []

    def probe(home, task):
        observed.append(status(c))
        result = original(home, task)
        observed.append(status(c))
        return result

    monkeypatch.setattr(home_tasks, "_step", probe)
    helper.replies = [ok(), ok()]
    assert home_tasks.tick(app.state.home)["status"] == "completed"
    before, after = observed
    assert not before["running"] and before["stage"] == "dispatching"
    assert before["plan"]["status"] == "running" and before["plan"]["completed"] == 0
    assert "准备" in before["summary"] and "完成" not in before["summary"]
    assert not before["vision"] and not before["attention"]
    assert after["plan"]["status"] == "completed" and after["plan"]["completed"] == 2
    assert len(helper.calls) == 4


@pytest.mark.parametrize(("state", "word"), [("cancelled", "取消"), ("paused", "暂停")])
def test_withdrawn_plan_never_shows_old_success(desk, state, word):
    app, c, helper = finished_then_planned(desk)
    if state == "cancelled":
        send(c, "取消刚才的Mac任务")
    else:
        paused = control(c, "pause", 0).raise_for_status().json()
        control(c, "resume", paused["revision"]).raise_for_status()
    current = status(c)
    assert current["plan"]["status"] == state
    assert word in current["summary"] and "已完成" not in current["summary"]
    assert home_tasks.tick(app.state.home) is None and len(helper.calls) == 2


def test_expired_previous_receipt_cannot_mark_next_plan_unknown(desk):
    app, c, helper = desk
    with app.state.db.tx() as s:
        app.state.db.add(s, "owner", "home_activity", dict(
            activity="desktop", desktop_revision=0, desktop_stage="acting",
            desktop_started_at=(datetime.now(UTC) - timedelta(minutes=11)).isoformat()
        ), "running")
    send(c, PAIR)
    current = status(c)
    assert current["plan"]["status"] == "awaiting_approval"
    assert "待确认" in current["summary"] and not helper.calls


def test_worker_lost_before_dispatch_stops_polling_and_cannot_replay(desk, monkeypatch):
    app, c, helper = desk
    send(c, PAIR)
    approve(c)

    def lost(home, task):
        raise SystemExit

    monkeypatch.setattr(home_tasks, "_step", lost)
    with pytest.raises(SystemExit):
        home_tasks.tick(app.state.home)
    with app.state.db.tx() as s:
        row = s.scalar(home_tasks._tasks())
        home._change(row, "running", lease_until=(datetime.now(UTC) - timedelta(minutes=1)).isoformat())
    current = status(c)
    assert current["stage"] == current["plan"]["status"] == "unknown"
    assert "待核实" in current["summary"] and not current["running"]
    assert home_tasks.tick(app.state.home)["status"] == "unknown"
    assert home_tasks.tick(app.state.home) is None and not helper.calls


def test_handoff_wins_even_before_first_receipt(desk, monkeypatch):
    app, c, helper = desk
    send(c, PAIR)
    approve(c)
    observed = []

    def intervene():
        paused = control(c, "pause", 0).raise_for_status().json()
        observed.append(control(c, "resume", paused["revision"]).raise_for_status().json())
        return True

    monkeypatch.setattr(home_tasks, "desktop_idle", intervene)
    assert home_tasks.tick(app.state.home)["status"] == "paused"
    assert observed[0]["stage"] == "stopping" and not observed[0]["running"]
    assert not helper.calls and status(c)["plan"]["status"] == "paused"
