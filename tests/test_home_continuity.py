"""Real owner queue, isolated PostgreSQL and simulated clocks. No external services."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest
from fairy import home_continuity as continuity
from fairy import home_library, home_spaces, home_tasks, store
from fairy.home import HomeService
from fairy.home_policy import HomePreferences
from fairy.store import Record, Store
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from tests.db import postgres_url

BASE = "/home/continuity"


@pytest.fixture
def lab(tmp_path, monkeypatch):
    (tmp_path / "separate-data").mkdir()
    monkeypatch.setenv("FAIRY_DATA_ROOT", str(tmp_path / "separate-data"))
    monkeypatch.setattr("fairy.home.machine_id", lambda: "fixture")
    monkeypatch.setattr(home_tasks, "desktop_idle", lambda: True)
    service = HomeService(Store(postgres_url()), tmp_path)
    service.configure_home(
        HomePreferences(
            enabled=True, desktop_enabled=True, activities=["game", "read", "douyin"]
        )
    )
    app = FastAPI()

    def owner(authorization: str = Header("")):
        if authorization not in ("owner-web", "owner-mobile"):
            raise HTTPException(403)

    def key(idempotency_key: str = Header(min_length=1)):
        return idempotency_key

    app.include_router(home_tasks.home_task_routes(service, owner, key))
    app.include_router(continuity.continuity_routes(service, owner, tmp_path))
    web = TestClient(app, headers={"Authorization": "owner-web"})
    phone = TestClient(app, headers={"Authorization": "owner-mobile"})
    return service, web, phone


def enqueue(client, **fields):
    return (
        client.post(
            "/home/tasks",
            headers={"Idempotency-Key": store.uid()},
            json=fields or {"kind": "activity", "activity": "game"},
        )
        .raise_for_status()
        .json()
    )


def board(client, space="life", **params):
    result = client.get(BASE, params={"space": space, **params}).raise_for_status()
    assert "no-store" in result.headers["Cache-Control"]
    return result.json()


def change(client, task, op, **fields):
    return client.post(
        f"{BASE}/{task['id']}/{op}",
        json={"space": task["space"], "revision": task["revision"], **fields},
    )


def test_two_sessions_continue_the_same_real_learning_step_after_restart(lab):
    service, web, phone = lab
    with service.db.tx() as s:
        rid = home_library.put(
            service.db,
            s,
            "private title",
            "1 箱 => 12 支\n2 箱 => 24 支\n3 箱 => 36 支",
        )["id"]
    assert board(phone)["selection"] == "none"
    task = enqueue(web, kind="learn", knowledge_id=rid)
    assert home_tasks.tick(service)["checkpoint"] == 1
    snapshot = board(web)
    assert snapshot["selection"] == "single"
    current = snapshot["tasks"][0]
    assert current["id"] == task["id"] and current["checkpoint"] == 1
    assert "private title" not in str(snapshot) and "12 支" not in str(snapshot)
    paused = change(web, current, "pause").raise_for_status().json()
    handoff = board(phone)["tasks"][0]
    assert handoff["revision"] == paused["revision"] and handoff["status"] == "paused"
    assert "核" in handoff["next_step"] and "resume" in handoff["actions"]
    assert change(phone, handoff, "resume").json()["status"] == "queued"
    # A delayed response or reconnect must never execute the same control twice.
    assert change(web, handoff, "resume").status_code == 409
    restarted = HomeService(service.db)
    assert home_tasks.tick(restarted)["checkpoint"] == 2
    assert home_tasks.tick(restarted) is None
    result = board(web)
    assert (
        result["selection"] == "none" and result["recent"][0]["status"] == "completed"
    )
    assert not result["recent"][0]["actions"]
    with service.db.sessions() as s:
        assert (
            len(service.rows(s, "home_learning"))
            == len(service.rows(s, "home_task"))
            == 1
        )


def test_space_and_owner_fences_revoke_and_stale_forms(lab):
    service, web, phone = lab
    with service.db.tx() as s:
        rid = home_library.put(
            service.db, s, "research", "isolated material", space="research"
        )["id"]
    task = enqueue(web, kind="learn", knowledge_id=rid, space="research")
    device = TestClient(web.app, headers={"Authorization": "device"})
    assert (
        device.get(BASE).status_code
        == change(device, task, "cancel").status_code
        == 403
    )
    assert (
        task["id"] not in str(board(phone, "work"))
        and board(web)["backlog"]["open"] == 0
    )
    assert change(phone, task, "pause", space="life").status_code == 404
    assert change(phone, task, "pause", revision=True).status_code == 422
    assert change(phone, task, "pause", approved=True).status_code == 422
    paused = change(phone, task, "pause").raise_for_status().json()
    with service.db.tx() as s:
        home_spaces.configure(
            service.db,
            s,
            "research",
            home_spaces.Policy(revision=0, goal="test", tools=[]),
        )
    assert change(web, paused, "resume").status_code == 403
    with service.db.tx() as s:
        home_library.revoke(s, s.get(Record, rid))
    data = board(phone, "research")
    assert rid not in str(data) and "resume" not in data["tasks"][0]["actions"]
    assert change(web, paused, "resume").status_code in (409, 410)
    assert change(web, paused, "cancel").json()["status"] == "cancelled"
    assert board(web, "research")["recent"][0]["status"] == "cancelled"
    service.stop()
    assert phone.get(BASE).status_code == 409


def test_choose_one_and_race_across_devices(lab):
    service, web, phone = lab
    first, second = enqueue(web), enqueue(phone)
    assert board(phone)["selection"] == "choose"
    paused = change(web, second, "pause").json()
    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(lambda c: change(c, paused, "resume"), [phone, web]))
    assert sorted(response.status_code for response in responses) == [200, 409]
    rows = {task["id"]: task for task in board(web)["tasks"]}
    assert rows[first["id"]]["revision"] == 1
    assert rows[second["id"]]["revision"] == paused["revision"] + 1
    with service.db.sessions() as s:
        assert not service.rows(s, "home_activity")


def test_approval_must_remain_explicit_and_unknown_only_checks_receipts(
    lab, monkeypatch
):
    service, web, phone = lab
    attempt = Mock(side_effect=RuntimeError("private failure"))
    monkeypatch.setattr(service, "run", attempt)
    task = enqueue(web, kind="activity", activity="douyin", action="next")
    assert "approve" not in board(phone)["tasks"][0]["actions"]
    assert change(phone, task, "approve").status_code == 422
    assert change(phone, task, "resume").status_code == 409
    route = "/home/tasks/" + task["id"] + "/approve"
    approved = web.post(route, json={"revision": task["revision"]}).json()
    paused = change(phone, approved, "pause").json()
    pending = change(phone, paused, "resume").raise_for_status().json()
    assert pending["status"] == "awaiting_approval" and home_tasks.tick(service) is None
    web.post(route, json={"revision": pending["revision"]}).raise_for_status()
    assert home_tasks.tick(service)["status"] == "unknown"
    current = board(phone)["tasks"][0]
    assert current["actions"] == ["recheck"] and "private failure" not in str(current)
    assert change(phone, current, "resume").status_code == 409
    assert change(phone, current, "recheck").json()["status"] == "unknown"
    assert home_tasks.tick(service) is None and attempt.call_count == 1


def test_lease_expiry_is_reported_without_claiming_or_running_work(lab, monkeypatch):
    service, web, _ = lab
    enqueue(web)
    monkeypatch.setattr(home_tasks, "_step", Mock(side_effect=KeyboardInterrupt))
    with pytest.raises(KeyboardInterrupt):
        home_tasks.tick(service)
    later = datetime.now(UTC) + timedelta(hours=1)
    monkeypatch.setattr(continuity, "_now", lambda: later)
    expired = board(web)
    assert expired["tasks"][0]["expired"] and expired["backlog"]["expired"] == 1
    assert not expired["tasks"][0]["actions"]
    assert board(web)["tasks"][0]["status"] == "running"
    assert home_tasks.tick(HomeService(service.db), later)["status"] == "queued"
    assert home_tasks._step.call_count == 1


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, "missing"),
        ({"alive": False}, "offline"),
        ({"age": 121}, "stale"),
        ({"status": "degraded"}, "degraded"),
        ({"age": -600}, "invalid"),
        ({"heartbeat_at": "not a date"}, "invalid"),
        ({}, "running"),
    ],
)
def test_worker_health_is_fresh_minimal_and_actionable(lab, monkeypatch, raw, expected):
    _, web, _ = lab
    now = datetime.now(UTC)
    monkeypatch.setattr(continuity, "_now", lambda: now)
    fake = (
        None
        if raw is None
        else {
            "alive": True,
            "status": "running",
            "cycle": 32,
            "pid": 47321,
            "error": "/not-for-display",
            "heartbeat_at": (now - timedelta(seconds=raw.get("age", 0))).isoformat(),
            **raw,
        }
    )
    monkeypatch.setattr(continuity, "read_status", lambda _, **kwargs: fake)
    data = board(web)
    assert data["worker"]["status"] == expected
    assert "not-for-display" not in str(data) and "pid" not in data["worker"]
    if expected != "running":
        assert data["worker"]["advice"]


def test_sixty_day_backtest_across_midnight_offline_restarts_and_history_window(
    lab, monkeypatch
):
    service, web, phone = lab
    clock = [datetime(2027, 1, 1, 15, 59, tzinfo=UTC)]
    monkeypatch.setattr(continuity, "_now", lambda: clock[0])
    monkeypatch.setattr(store, "now", lambda: clock[0].isoformat())
    finished = {}

    def run(_home, task):
        assert task["id"] not in finished
        finished[task["id"]] = clock[0]
        return {"status": "completed", "checkpoint": 1}

    monkeypatch.setattr(home_tasks, "_step", run)
    for day in range(60):
        enqueue(web, kind="activity", activity="game", due_at=clock[0].isoformat())
        clock[0] += timedelta(minutes=2)
        if (
            day % 7 != 0
        ):  # No worker overnight once a week. Drain the old queue on restart.
            restart = HomeService(service.db)
            while home_tasks.tick(restart, clock[0]) is not None:
                pass
        data = board(phone)
        assert data["backlog"]["due"] == data["backlog"]["carried"] == int(day % 7 == 0)
        clock[0] += timedelta(days=1, minutes=-2)
    final = board(phone)
    assert len(finished) == 60 and final["backlog"]["open"] == 0
    # Work scheduled on outage day 14 completes inside the reporting interval.
    expected = sum(at > clock[0] - timedelta(days=45) for at in finished.values())
    assert (
        final["history"]["days"] == 45
        and final["history"]["completed"] == expected == 46
    )
    assert len(final["recent"]) <= 5


def test_owner_cookie_to_mobile_session_and_revoke_after_logout_or_host_change(
    tmp_path, monkeypatch
):
    from fairy.app import create_app
    from fairy.web_login import WebLogin

    password = tmp_path / "login"
    monkeypatch.setenv("FAIRY_WEB_PASSWORD_FILE", str(password))
    monkeypatch.setenv("FAIRY_DATA_ROOT", str(tmp_path))
    monkeypatch.setattr("fairy.home.machine_id", lambda: "same-machine")
    WebLogin(str(password)).set_password("fixture-pass")
    app = create_app(
        postgres_url(), token="fixture-token", secrets_dir=tmp_path / "vault"
    )
    app.state.home.configure_home(HomePreferences(enabled=True, activities=["game"]))
    web = TestClient(app, headers={"Origin": "http://testserver"})
    mobile = TestClient(app, headers={"Origin": "http://testserver"})
    web.post("/auth/login", json={"password": "fixture-pass"}).raise_for_status()
    session = mobile.post(
        "/api/v1/auth/login", json={"password": "fixture-pass"}
    ).json()
    mobile.headers["Authorization"] = "Bearer " + session["access_token"]
    paired = web.post(
        "/v2/devices", headers={"Idempotency-Key": "pair"}, json={"name": "fixture"}
    ).json()
    task = (
        web.post(
            "/v2/home/tasks",
            headers={"Idempotency-Key": "job"},
            json={"kind": "activity", "activity": "game"},
        )
        .raise_for_status()
        .json()
    )
    control = BASE + "/" + task["id"]
    web.post(
        "/v2" + control + "/pause", json={"space": "life", "revision": 1}
    ).raise_for_status()
    read = mobile.get("/api/v1" + BASE).raise_for_status().json()["tasks"][0]
    assert read["status"] == "paused" and read["id"] == task["id"]
    device = TestClient(app, headers={"Authorization": "Bearer " + paired["token"]})
    change_body = {"space": "life", "revision": read["revision"]}
    assert device.get("/api/v1" + BASE).status_code == 403
    assert device.post("/v2" + control + "/resume", json=change_body).status_code == 403
    mobile.post("/api/v1" + control + "/resume", json=change_body).raise_for_status()
    assert web.get("/v2" + BASE).json()["tasks"][0]["status"] == "queued"
    mobile.post("/api/v1/auth/logout").raise_for_status()
    assert mobile.get("/api/v1" + BASE).status_code == 401
    monkeypatch.setattr("fairy.home.machine_id", lambda: "new-machine")
    result = web.post("/v2" + control + "/pause", json={"space": "life", "revision": 3})
    assert (
        result.status_code == 409 and result.json()["detail"] == "home_machine_changed"
    )


def test_committed_action_receipt_is_recovered_instead_of_rerunning(lab):
    from fairy.home import _change

    service, web, phone = lab
    task = enqueue(web)
    # A result committed just before the interrupted caller could store its checkpoint.
    with service.db.tx() as s:
        row = s.get(Record, task["id"])
        receipt = service.db.add(
            s, "owner", "home_activity", {"activity": "game"}, "completed"
        )
        service.remember_result(s, "interrupted-dispatch", {}, {"id": receipt.id})
        _change(row, "paused", dispatch_key="interrupted-dispatch")
    current = board(phone)["tasks"][0]
    result = change(phone, current, "resume").raise_for_status().json()
    assert result["status"] == "completed" and result["checkpoint"] == 1
    assert home_tasks.tick(service) is None
    assert board(web)["history"]["recovered"] == 1


def test_multiple_pages_keep_backlog_scoped_and_reachable(lab):
    service, web, phone = lab
    with service.db.tx() as s:
        for _ in range(30):
            home_tasks._create(
                service.db,
                s,
                home_tasks.HomeTaskInput(kind="activity", activity="game"),
            )
    page = board(web)
    more = board(phone, offset=page["next_offset"])
    assert page["backlog"]["open"] == more["backlog"]["due"] == 30
    assert more["next_offset"] is None and more["selection"] == "choose"
    assert len({t["id"] for t in page["tasks"] + more["tasks"]}) == 30
    assert board(web, "work")["backlog"]["open"] == 0


def test_handoff_does_not_suggest_waiting_while_paused_and_explains_blockers(lab):
    service, web, phone = lab
    task = enqueue(web)
    paused = change(web, task, "pause").json()
    hint = board(phone)["tasks"][0]["next_step"]
    assert "继续" in hint and "等待后台" not in hint
    assert change(phone, paused, "resume").json()["status"] == "queued"
    prefs = service.status()["preferences"]
    service.configure_home(HomePreferences(**{**prefs, "daily_limit": 3}))
    assert home_tasks.tick(service)["status"] == "blocked"
    blocked = board(web)["tasks"][0]
    assert "设置" in blocked["next_step"]
    assert change(web, blocked, "recheck").json()["status"] == "queued"
    assert home_tasks.tick(service)["status"] == "completed"
    assert board(phone)["history"]["incidents"] == 1


def test_family_backoff_survives_restart_caps_and_records_only_transitions(
    tmp_path, monkeypatch, caplog
):
    import json
    import stat

    from fairy import worker

    clock = [datetime(2027, 1, 1, 23, 59, tzinfo=UTC)]
    monkeypatch.setattr(worker, "_home_clock", lambda: clock[0], raising=False)
    tick = Mock(side_effect=RuntimeError("sensitive title and /private/file"))
    monkeypatch.setattr(HomeService, "tick", tick)
    path = tmp_path / "home-cycle.json"
    for count, delay in enumerate([120, 240, 480, 900, 900, 900], 1):
        assert not worker.home_cycle(None, tmp_path)
        assert tick.call_count == count
        assert path.exists() and stat.S_IMODE(path.stat().st_mode) == 0o600
        assert json.loads(path.read_text()) == {
            "failures": count,
            "failed_at": clock[0].isoformat(),
        }
        saved = path.stat().st_ino
        info = worker.read_home_status(tmp_path)
        assert info["status"] == "backoff" and info["failures"] == count
        assert datetime.fromisoformat(info["retry_at"]) == clock[0] + timedelta(
            seconds=delay
        )
        clock[0] += timedelta(seconds=delay - 1)
        worker.home_cycle(None, tmp_path)
        assert tick.call_count == count and path.stat().st_ino == saved
        clock[0] += timedelta(seconds=1)
        assert worker.read_home_status(tmp_path)["status"] == "due"
    assert "sensitive title" not in caplog.text
    tick.side_effect = None
    assert worker.home_cycle(None, tmp_path)
    assert tick.call_count == 7
    assert json.loads(path.read_text()) == {
        "failures": 0,
        "recovered_at": clock[0].isoformat(),
    }
    assert worker.read_home_status(tmp_path)["status"] == "recovered"
    saved = path.stat().st_ino
    clock[0] += timedelta(days=2)
    assert worker.home_cycle(None, tmp_path)
    assert path.stat().st_ino == saved and not list(tmp_path.glob("*.tmp"))


def test_clock_rollback_and_corrupt_home_status_are_not_permanent_blocks(
    tmp_path, monkeypatch
):
    from fairy import worker

    clock = [datetime(2027, 1, 1, tzinfo=UTC)]
    monkeypatch.setattr(worker, "_home_clock", lambda: clock[0], raising=False)
    tick = Mock(side_effect=[RuntimeError("failure"), None, None])
    monkeypatch.setattr(HomeService, "tick", tick)
    assert not worker.home_cycle(None, tmp_path)
    clock[0] -= timedelta(days=7)
    assert worker.read_home_status(tmp_path)["status"] == "due"
    assert worker.home_cycle(None, tmp_path)
    path = tmp_path / "home-cycle.json"
    path.write_text('{"failures":-99,"failed_at":"private note"}')
    info = worker.read_home_status(tmp_path)
    assert info["status"] == "invalid" and "private note" not in str(info)
    assert worker.home_cycle(None, tmp_path) and tick.call_count == 3


def test_home_failures_do_not_delay_reminders_or_change_main_heartbeat(
    lab, tmp_path, monkeypatch
):
    from fairy import worker
    from fairy.autonomy import AutonomyService

    service, web, _ = lab
    db = service.db
    with db.tx() as s:
        db.add(s, "owner", "card", {"subtype": "reminder", "remind_at": store.now()})
    tick = Mock(side_effect=RuntimeError("private label"))
    monkeypatch.setattr(HomeService, "tick", tick)
    assert not worker.home_cycle(db, tmp_path)
    assert worker.run_cycle(
        db, AutonomyService(db), tmp_path, store.now(), 1, check_initiative=False
    )
    assert worker.read_status(tmp_path)["reminders_dispatched"] == 1
    data = board(web)
    assert data["worker"]["status"] == "running"
    assert (
        data["home_cycle"]["status"] == "backoff"
        and data["home_cycle"]["failures"] == 1
    )
    assert "private label" not in str(data)
    assert tick.call_count == 1


def test_once_still_runs_exactly_one_home_check_during_backoff(
    lab, tmp_path, monkeypatch
):
    import sys

    from fairy import worker

    service, _, _ = lab
    monkeypatch.setattr(worker, "Store", lambda _: service.db)
    monkeypatch.setattr(worker, "run_cycle", Mock(return_value=True))
    monkeypatch.setattr(worker.signal, "signal", lambda *_: None)
    monkeypatch.setenv("FAIRY_DATABASE_URL", "isolated")
    monkeypatch.setattr(sys, "argv", ["worker", "--once", "--state-dir", str(tmp_path)])
    tick = Mock(side_effect=[RuntimeError("failed"), None])
    monkeypatch.setattr(HomeService, "tick", tick)
    assert worker.main() == 1
    assert worker.main() == 0
    assert (
        tick.call_count == 2
        and worker.read_home_status(tmp_path)["status"] == "recovered"
    )


def test_temporary_storage_failure_never_forgets_delay_or_leaves_recovery_stale(
    tmp_path, monkeypatch
):
    from fairy import worker

    clock = [datetime(2027, 2, 1, tzinfo=UTC)]
    monkeypatch.setattr(worker, "_home_clock", lambda: clock[0])
    tick = Mock(side_effect=[RuntimeError(), RuntimeError(), None, None, None])
    monkeypatch.setattr(HomeService, "tick", tick)
    save = worker._save_home_marker
    attempts = []

    def intermittently_failing(directory, marker):
        attempts.append(marker["failures"])
        if len(attempts) in (2, 3):
            raise OSError("private path")
        save(directory, marker)

    monkeypatch.setattr(worker, "_save_home_marker", intermittently_failing)
    memory = {}
    assert not worker.home_cycle(None, tmp_path, marker=memory)
    clock[0] += timedelta(minutes=2)
    assert not worker.home_cycle(None, tmp_path, marker=memory)
    clock[0] += timedelta(minutes=3)
    worker.home_cycle(None, tmp_path, marker=memory)
    assert tick.call_count == 2
    clock[0] += timedelta(minutes=1)
    for _ in range(3):
        assert worker.home_cycle(None, tmp_path, marker=memory)
        clock[0] += timedelta(minutes=1)
    assert worker.read_home_status(tmp_path)["status"] == "recovered"
    assert attempts == [1, 2, 0, 0]


@pytest.mark.parametrize("once", [False, True])
def test_slow_home_check_warns_once_then_clears_without_replaying(
    lab, tmp_path, monkeypatch, caplog, once
):
    """Drive the real supervisor with an unfinished Future and a wall-clock rollback."""
    import json
    import signal
    import sys
    from concurrent.futures import Future
    from contextlib import nullcontext
    from types import SimpleNamespace

    from fairy import worker

    service, web, _ = lab
    future = Future()
    pool = Mock()
    pool.submit.return_value = future
    monkeypatch.setattr(worker, "ThreadPoolExecutor", lambda **_: nullcontext(pool))
    monkeypatch.setattr(worker, "Store", lambda _: service.db)
    monkeypatch.setenv("FAIRY_DATABASE_URL", "isolated")
    args = ["worker", "--state-dir", str(tmp_path)]
    monkeypatch.setattr(sys, "argv", args + (["--once"] if once else []))
    handlers = {}
    monkeypatch.setattr(worker.signal, "signal", handlers.__setitem__)
    reminders = Mock(return_value=["private reminder"])
    monkeypatch.setattr(worker, "dispatch_due_reminders", reminders)
    monkeypatch.setattr("fairy.initiative.publish_due", lambda *_: None)
    monkeypatch.setattr("fairy.initiative.reflect_idle", lambda *_: 0)
    monkeypatch.setattr("fairy.initiative_push.deliver_pending", lambda *_: None)
    start = datetime.now(UTC)
    elapsed = 0

    def wall():
        return start + timedelta(seconds=elapsed % 180)

    monkeypatch.setattr(continuity, "_now", wall)
    monkeypatch.setattr(worker, "now", lambda: wall().isoformat())
    snapshots = []

    def advance(_delay):
        nonlocal elapsed
        elapsed += 60
        if elapsed == 420:
            future.set_result(True)
        assert elapsed <= 480

    monkeypatch.setattr(worker, "time", SimpleNamespace(monotonic=lambda: elapsed, sleep=advance))

    def wait_for_home(futures, timeout):
        from concurrent.futures import wait

        assert 0 < timeout <= 60 and list(futures) == [future]
        advance(timeout)
        return wait(futures, timeout=0)

    monkeypatch.setattr(worker, "wait", wait_for_home, raising=False)
    # Fail promptly on the old blocking --once implementation.
    result = future.result

    def completed_result(*a, **kw):
        assert future.done()
        return result(*a, **kw)

    monkeypatch.setattr(future, "result", completed_result)
    write = worker.write_status

    def observe(directory, payload):
        write(directory, payload)
        assert "private reminder" not in json.dumps(payload)
        # The generic worker endpoint is also visible to paired devices.
        assert "home_stalled_seconds" not in worker.read_status(directory)
        snapshots.append(board(web)["worker"])
        if elapsed == 420:
            handlers[signal.SIGTERM](None, None)

    monkeypatch.setattr(worker, "write_status", observe)
    assert worker.main() == 0
    assert pool.submit.call_count == 1
    assert reminders.call_count == (1 if once else 8)
    assert all(item["status"] == "running" for item in snapshots)
    assert [item.get("home_stalled_seconds") for item in snapshots] == [
        None, None, None, None, None, 300, 360, None,
    ]
    assert caplog.text.count("Home cycle stalled") == 1
    assert "private reminder" not in caplog.text
    assert not (tmp_path / "home-cycle.json").exists()


def test_stalled_signal_is_bound_to_a_fresh_live_worker(lab, tmp_path):
    import os

    from fairy import worker
    from fairy.autonomy import AutonomyService

    service, web, _ = lab
    heartbeat = {
        "pid": os.getpid(),
        "heartbeat_at": store.now(),
        "status": "degraded",
        "home_stalled_seconds": 330,
    }
    worker.write_status(tmp_path, heartbeat)
    assert board(web)["worker"]["home_stalled_seconds"] == 330
    # Even a rollback past startup cannot hide a live monotonic timeout.
    future_start = (datetime.now(UTC) + timedelta(days=3)).isoformat()
    worker.write_status(tmp_path, {**heartbeat, "started_at": future_start})
    state = board(web)["worker"]
    assert state["status"] == "invalid" and state["home_stalled_seconds"] == 330
    for patch in [
        {"heartbeat_at": (datetime.now(UTC) - timedelta(minutes=10)).isoformat()},
        {"heartbeat_at": future_start},
        {"pid": None},
        {"pid": True},
        {"home_stalled_seconds": True},
        {"home_stalled_seconds": "private task"},
        {"home_stalled_seconds": 299},
    ]:
        worker.write_status(tmp_path, {**heartbeat, **patch})
        state = board(web)["worker"]
        assert "home_stalled_seconds" not in state and "private task" not in str(state)
    # A new process writes its own heartbeat, never inheriting a stuck Future.
    worker.write_status(tmp_path, heartbeat)
    assert worker.run_cycle(
        service.db, AutonomyService(service.db), tmp_path, store.now(), 1, check_initiative=False
    )
    assert "home_stalled_seconds" not in board(web)["worker"]
