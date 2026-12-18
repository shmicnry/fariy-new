"""Exercise the durable owner queue without invoking a desktop app or the network."""

import json
from datetime import UTC, datetime, timedelta
from threading import Event, Thread
from unittest.mock import Mock

import pytest
from fairy import home_library, home_tasks
from fairy.home import HomeService
from fairy.home_policy import HomePreferences
from fairy.store import Record, Store
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from tests.db import postgres_url


@pytest.fixture
def queue(monkeypatch):
    from fairy import embodiment
    db = Store(postgres_url())
    assert embodiment.bind(db)
    home = HomeService(db)
    home.configure_home(
        HomePreferences(enabled=True, desktop_enabled=True, activities=["read", "game", "douyin"])
    )
    app = FastAPI()

    def owner(authorization: str = Header("")):
        if authorization != "owner":
            raise HTTPException(403)

    def key(idempotency_key: str = Header(min_length=1)):
        return idempotency_key

    app.include_router(home_tasks.home_task_routes(home, owner, key))
    client = TestClient(app, headers={"Authorization": "owner"})
    monkeypatch.setattr(home_tasks, "desktop_idle", lambda: True)
    return home, client


def post(client, key="task", **values):
    return client.post("/home/tasks", headers={"Idempotency-Key": key}, json=values)


def change(client, task, op):
    return client.post(f"/home/tasks/{task['id']}/{op}", json={"revision": task["revision"]})


def test_scheduled_action_runs_once_and_replays_live_status(queue):
    home, client = queue
    due = datetime.now(UTC) + timedelta(hours=1)
    body = {"kind": "activity", "activity": "game", "space": "life", "due_at": due.isoformat()}
    assert client.get("/home/tasks", headers={"Authorization": "device"}).status_code == 403
    assert client.post("/home/tasks", json=body).status_code == 422
    assert post(client, **{**body, "space": "work"}).status_code == 422
    assert post(client, **{**body, "due_at": "2026-12-12T12:00:00"}).status_code == 422
    task = post(client, **body).raise_for_status().json()
    assert task["status"] == "queued" and task["revision"] == 1
    assert post(client, **{**body, "activity": "read"}).status_code == 409
    assert home_tasks.tick(home, due - timedelta(seconds=1)) is None
    paused = change(client, task, "pause").raise_for_status().json()
    assert paused["status"] == "paused"
    assert change(client, task, "cancel").status_code == 409
    assert home_tasks.tick(home, due) is None
    assert change(client, paused, "resume").raise_for_status().json()["status"] == "queued"
    result = home_tasks.tick(HomeService(home.db), due)
    assert result["status"] == "completed" and result["result_id"]
    assert home_tasks.tick(home, due) is None
    assert post(client, **body).json()["status"] == "completed"
    detail = client.get("/home/tasks/" + task["id"]).raise_for_status()
    assert "no-store" in detail.headers["cache-control"]
    assert "summary" not in detail.text and "game_finished" not in detail.text
    assert [e["status"] for e in detail.json()["events"]] == [
        "queued",
        "paused",
        "queued",
        "running",
        "completed",
    ]
    assert client.get("/home/tasks?space=work").json()["tasks"] == []
    assert len(client.get("/home/tasks").json()["tasks"]) == 1
    assert change(client, result, "resume").status_code == 409


def test_approval_and_unknown_desktop_never_replayed(queue, monkeypatch):
    home, client = queue
    action = Mock(side_effect=RuntimeError("sensitive failure"))
    monkeypatch.setattr(home, "run", action)
    task = post(client, kind="activity", activity="douyin", action="next").json()
    assert task["status"] == "awaiting_approval" and home_tasks.tick(home) is None
    assert change(client, task, "resume").status_code == 409
    approved = change(client, task, "approve").raise_for_status().json()
    assert approved["status"] == "queued"
    result = home_tasks.tick(home)
    assert result["status"] == "unknown"
    assert "sensitive" not in json.dumps(result)
    assert change(client, result, "resume").status_code == 409
    assert change(client, result, "recheck").raise_for_status().json()["status"] == "unknown"
    assert home_tasks.tick(home, datetime.now(UTC) + timedelta(days=1)) is None
    assert action.call_count == 1


def test_exploration_is_scoped_and_private(queue, monkeypatch):
    home, client = queue
    for invalid in (
        "http://www.douyin.com/video/1",
        "https://douyin.com.evil.site/1",
        "https://u@douyin.com/1",
        "https://www.douyin.com/video/1?token=abcd",
        "https://127.0.0.1/",
        "https://douyin.com:8443/1",
    ):
        assert post(client, kind="explore", url=invalid).status_code == 422
    assert post(client, kind="explore", space="research").status_code == 422
    assert post(client, kind="explore", activity="read").status_code == 403
    cfg = home.status()["preferences"]
    home.configure_home(HomePreferences(**{**cfg, "auto_learn": True, "autonomous": True}))
    task = (
        post(client, kind="explore", url="https://www.douyin.com/video/123456")
        .raise_for_status()
        .json()
    )
    assert task["status"] == "awaiting_approval"
    assert "123456" not in client.get("/home/tasks").text
    detail = client.get("/home/tasks/" + task["id"]).json()
    assert detail["approval"]["url"] == "https://www.douyin.com/video/123456"
    assert "url" not in detail and "dispatch_key" not in detail
    assert post(client, "short", kind="explore", url="https://v.douyin.com/abc42/").status_code == 200
    assert change(client, task, "approve").status_code == 200
    monkeypatch.setattr(home_tasks, "_step", lambda *args: {"status": "completed", "checkpoint": 1})
    assert home_tasks.tick(home)["status"] == "completed"


def test_learning_is_idempotent_resumable_and_withdrawal_safe(queue, monkeypatch):
    home, client = queue
    with home.db.tx() as s:
        rid = home_library.put(home.db, s, "隐藏标题", "绝不泄露的正文")["id"]
    assert post(client, kind="learn", knowledge_id=rid, space="work").status_code in (404, 409)
    with home.db.tx() as s:
        task = home_tasks.enqueue_learning(home.db, s, rid, "life")
        assert task["id"] == home_tasks.enqueue_learning(home.db, s, rid, "life")["id"]
    step = Mock(return_value={"status": "queued", "checkpoint": 4, "summary": "绝不泄露的正文"})
    monkeypatch.setattr(home_tasks, "_step", step)
    first = home_tasks.tick(home)
    assert first["checkpoint"] == 4 and first["status"] == "queued"
    assert "绝不泄露" not in client.get("/home/tasks/" + task["id"]).text
    with home.db.tx() as s:
        home_library.revoke(s, s.get(Record, rid))
    assert home_tasks.tick(home)["status"] == "cancelled"
    assert step.call_count == 1
    assert "隐藏标题" not in client.get("/home/tasks").text


def test_committed_learning_is_closed_before_disk_sync(queue, monkeypatch):
    home, client = queue
    with home.db.tx() as s:
        rid = home_library.put(home.db, s, "装箱", "1 箱 => 12 支\n2 箱 => 24 支\n3 箱 => 36 支")["id"]
    task = post(client, kind="learn", knowledge_id=rid).raise_for_status().json()
    assert home_tasks.tick(home)["checkpoint"] == 1
    attempts = []

    def fail_sync(_db):
        current = client.get("/home/tasks/" + task["id"]).raise_for_status().json()
        attempts.append((current["status"], change(client, current, "cancel").status_code))
        raise OSError("disk unavailable")

    monkeypatch.setattr(home.storage, "sync", fail_sync)
    result = home_tasks.tick(home)
    assert attempts == [("completed", 409)]
    assert result["status"] == "completed" and result["checkpoint"] == 2
    with home.db.sessions() as s:
        assert s.get(Record, result["result_id"]).status == "active"


def test_committed_exploration_survives_worker_exit_before_return(queue, monkeypatch):
    from fairy import home_explore

    home, client = queue
    cfg = home.status()["preferences"]
    home.configure_home(HomePreferences(**{**cfg, "auto_learn": True, "autonomous": True}))
    home.storage.save_source("read", "01.txt", "北海公园的湖水倒映着白塔。".encode())
    home.storage.save_source("read", "02.txt", "春风吹开湖边的玉兰花。".encode())
    monkeypatch.setattr(home_explore.initiative, "_locale_allowed", lambda *_: True)
    monkeypatch.setattr(home_explore, "resources", lambda *_: {"free_mib": 500, "memory_mib": 500})
    task = post(client, kind="explore", activity="read").raise_for_status().json()
    commit = home_explore._commit

    def commit_then_exit(*args, **kwargs):
        commit(*args, **kwargs)
        raise SystemExit

    monkeypatch.setattr(home_explore, "_commit", commit_then_exit)
    with pytest.raises(SystemExit):
        home_tasks.tick(home)
    current = client.get("/home/tasks/" + task["id"]).raise_for_status().json()
    assert current["status"] == "completed" and current["checkpoint"] == 1
    with home.db.sessions() as s:
        assert s.get(Record, current["result_id"]).status == "completed"
    child = home_tasks.tick(HomeService(home.db), datetime.now(UTC) + timedelta(hours=1))
    assert child["kind"] == "learn" and child["checkpoint"] == 1


def test_cancel_during_work_fences_late_completion_and_second_worker(queue, monkeypatch):
    home, client = queue
    task = post(client, kind="activity", activity="game").json()
    started, proceed = Event(), Event()

    def step(_home, _task):
        started.set()
        assert proceed.wait(5)
        return {"status": "completed", "checkpoint": 1}

    monkeypatch.setattr(home_tasks, "_step", step)
    thread = Thread(target=home_tasks.tick, args=(home,))
    thread.start()
    try:
        assert started.wait(5)
        assert home_tasks.tick(HomeService(home.db)) is None
        with home.db.sessions() as s:
            assert home_tasks.busy(s)
            assert not home_tasks.busy(s, datetime.now(UTC) + timedelta(hours=1))
        working = client.get("/home/tasks/" + task["id"]).json()
        assert change(client, working, "cancel").raise_for_status().json()["status"] == "cancelled"
    finally:
        proceed.set()
        thread.join(timeout=5)
    assert client.get("/home/tasks/" + task["id"]).json()["status"] == "cancelled"


@pytest.mark.parametrize("activity,expected", [("game", "queued"), ("douyin", "unknown")])
def test_stale_lease_only_retries_safe_actions(queue, monkeypatch, activity, expected):
    home, client = queue
    task = post(client, kind="activity", activity=activity).json()
    if task["status"] == "awaiting_approval":
        change(client, task, "approve").raise_for_status()
    crash = Mock(side_effect=KeyboardInterrupt)
    monkeypatch.setattr(home_tasks, "_step", crash)
    with pytest.raises(KeyboardInterrupt):
        home_tasks.tick(home)
    current = datetime.now(UTC) + timedelta(hours=1)
    assert home_tasks.tick(HomeService(home.db), current)["status"] == expected
    assert crash.call_count == 1
    assert change(client, client.get("/home/tasks/" + task["id"]).json(), "cancel").status_code == 200
    assert home_tasks.tick(home, current) is None


def test_preferences_change_requires_recheck(queue):
    home, client = queue
    post(client, kind="activity", activity="game").raise_for_status()
    cfg = home.status()["preferences"]
    home.configure_home(HomePreferences(**{**cfg, "daily_limit": 4}))
    blocked = home_tasks.tick(home)
    assert blocked["status"] == "blocked"
    assert change(client, blocked, "recheck").raise_for_status().json()["status"] == "queued"
    assert home_tasks.tick(home)["status"] == "completed"


def test_old_approval_cannot_cross_policy_change_or_shutdown(queue):
    home, client = queue
    task = post(client, kind="activity", activity="douyin").json()
    cfg = home.status()["preferences"]
    home.configure_home(HomePreferences(**{**cfg, "daily_limit": 4}))
    assert change(client, task, "approve").status_code == 409
    refreshed = change(client, task, "recheck").raise_for_status().json()
    change(client, refreshed, "approve").raise_for_status()
    with home.db.tx() as s:
        home_tasks.stop_tasks(home.db, s)
    assert home_tasks.tick(home) is None
    paused = client.get("/home/tasks/" + task["id"]).json()
    assert paused["status"] == "paused"
    assert change(client, paused, "resume").json()["status"] == "awaiting_approval"


def test_policy_disabled_during_work_and_invalid_aliases(queue):
    from fairy.home_spaces import Policy, configure

    home, client = queue
    with home.db.tx() as s:
        rid = home_library.put(home.db, s, "研究", "材料", space="research")["id"]
    task = post(client, kind="learn", knowledge_id=rid, space="research").raise_for_status().json()
    with home.db.tx() as s:
        configure(home.db, s, "research", Policy(revision=0, goal="仅检索", tools=["search"]))
    assert home_tasks.tick(home)["code"] == "space_tool_disabled"
    assert change(client, client.get("/home/tasks/" + task["id"]).json(), "recheck").status_code == 403
    assert post(client, kind="activity", activity="game", application="../bin/bash").status_code == 422
    assert post(client, kind="activity", activity="douyin", action=" next ").status_code == 422
    assert post(client, kind="activity", activity="douyin", application="..").status_code == 422
    assert post(client, kind="activity", activity="game", approved=True).status_code == 422


def test_cancel_before_activity_dispatch_prevents_actual_action(queue, monkeypatch):
    home, client = queue
    task = post(client, kind="activity", activity="game").raise_for_status().json()
    original = home.run
    performed = Mock()
    monkeypatch.setattr(home, "_perform", performed)

    def cancel_before_reservation(*args, **kwargs):
        current = client.get("/home/tasks/" + task["id"]).raise_for_status().json()
        change(client, current, "cancel").raise_for_status()
        return original(*args, **kwargs)

    monkeypatch.setattr(home, "run", cancel_before_reservation)
    assert home_tasks.tick(home)["status"] == "cancelled"
    performed.assert_not_called()


def test_waiting_desktop_rechecks_require_new_approval(queue, monkeypatch):
    home, client = queue
    task = post(client, kind="activity", activity="douyin", action="next").json()
    change(client, task, "approve").raise_for_status()
    monkeypatch.setattr(home_tasks, "desktop_idle", lambda: False)
    result = home_tasks.tick(home)
    assert result["status"] == "blocked" and result["code"] == "desktop_busy"
    again = change(client, result, "recheck").raise_for_status().json()
    assert again["status"] == "awaiting_approval"
    assert home_tasks.tick(home) is None


def test_stop_and_rebinding_do_not_release_prior_desktop_approval(queue, monkeypatch):
    home, client = queue
    task = post(client, kind="activity", activity="douyin").json()
    change(client, task, "approve").raise_for_status()
    home.stop()
    assert home_tasks.tick(home) is None
    cfg = home.status()["preferences"]
    monkeypatch.setattr("fairy.home.machine_id", lambda: "newhost")
    home.configure_home(HomePreferences(**{**cfg, "enabled": True, "desktop_enabled": True}))
    paused = client.get("/home/tasks/" + task["id"]).raise_for_status().json()
    assert paused["status"] == "paused"
    assert change(client, paused, "resume").json()["status"] == "awaiting_approval"


def test_exploration_requires_learning_permission(queue):
    from fairy.home_spaces import Policy, configure

    home, client = queue
    cfg = home.status()["preferences"]
    home.configure_home(HomePreferences(**{**cfg, "auto_learn": True, "autonomous": True}))
    with home.db.tx() as s:
        configure(home.db, s, "life", Policy(revision=0, goal="收录", tools=["import"]))
    assert post(client, kind="explore", activity="read").status_code == 403
