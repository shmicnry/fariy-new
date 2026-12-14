"""V14 task consent, against disposable PostgreSQL without desktop or network access."""

from unittest.mock import Mock

import pytest
from fastapi import HTTPException

from fairy import home_consent, home_tasks
from fairy.home import HomeService
from fairy.home_policy import HomePreferences
from fairy.store import Record, Store, uid, view
from tests.db import postgres_url

POST = {"kind": "explore", "url": "https://www.douyin.com/video/123456"}
APP = {"kind": "activity", "activity": "desktop", "action": "open", "application": "Calculator"}


@pytest.fixture
def home(monkeypatch):
    service = HomeService(Store(postgres_url()))
    service.configure_home(HomePreferences(
        enabled=True, autonomous=True, auto_learn=True, desktop_enabled=True,
        activities=["desktop", "game", "douyin", "music"],
    ))
    service.configure(0, {"mac_execute": True, "mac_allowed_apps": ["Calculator", "Chess", "微信"]})
    monkeypatch.setattr(home_tasks, "desktop_idle", lambda: True)
    return service


def add(home, body=APP, **kwargs):
    task = home_tasks.enqueue(home, home_tasks.HomeTaskInput(**{**body, **kwargs}), uid())
    with home.db.sessions() as s:
        return view(s.get(Record, task["id"]))


def answer(home, task, choice="allow_always"):
    with home.db.tx() as s:
        row = s.get(Record, task["id"])
        home_consent.decide(home.db, s, row, choice)
        return view(row)


def test_once_and_rejection_never_leave_a_grant(home):
    first = add(home)
    assert first["status"] == "awaiting_approval"
    assert answer(home, first, "allow_once")["status"] == "queued"
    with pytest.raises(HTTPException, match="task_transition_denied"):
        answer(home, first)
    second = add(home)
    assert answer(home, second, "reject")["status"] == "cancelled"
    assert add(home)["status"] == "awaiting_approval"
    with home.db.sessions() as s:
        assert home_consent.grants(s) == []


def test_detached_old_approval_cannot_create_a_grant_after_cancellation(home):
    first = add(home)
    with home.db.sessions() as s:
        stale = s.get(Record, first["id"])
    answer(home, first, "reject")
    with home.db.tx() as s, pytest.raises(HTTPException, match="task_transition_denied"):
        home_consent.decide(home.db, s, stale, "allow_always")
    assert add(home)["status"] == "awaiting_approval"


@pytest.mark.parametrize("body,other", [
    (APP, {"application": "Chess"}),
    (POST, {"url": "https://www.douyin.com/video/123457"}),
    (POST, {"url": "https://www.douyin.com/note/123456"}),
])
def test_scope_survives_restart_but_revocation_fences_queue(home, monkeypatch, body, other):
    first, duplicate = add(home, body), add(home, body)
    target = body.get("application") or body["url"]
    card = home_consent.describe(first)
    assert target in card["detail"] and card["persistent"]
    assert answer(home, first)["status"] == answer(home, duplicate)["status"] == "queued"
    again = HomeService(home.db)
    automatic = add(again, body)
    assert automatic["status"] == "queued"
    assert add(again, body, **other)["status"] == "awaiting_approval"
    with home.db.tx() as s:
        grant, = home_consent.grants(s)
        assert target in grant["detail"]
        assert set(grant) == {"id", "revision", "title", "detail", "created_at"}
        with pytest.raises(HTTPException, match="revision_conflict"):
            home_consent.revoke(home.db, s, grant["id"], grant["revision"] + 1)
        home_consent.revoke(home.db, s, grant["id"], grant["revision"])
        assert home_consent.grants(s) == []
    step = Mock()
    monkeypatch.setattr(home_tasks, "_step", step)
    assert home_tasks.tick(again) is None
    step.assert_not_called()
    with home.db.sessions() as s:
        paused = s.get(Record, automatic["id"])
        assert paused.status == "paused"
        assert home_tasks._control(home, paused.id, "resume", paused.revision)["status"] == "awaiting_approval"
    assert add(home, body)["status"] == "awaiting_approval"


@pytest.mark.parametrize("body", [
    {**APP, "application": "微信"},
    {**APP, "application": "com.apple.anything"},
    {**APP, "action": "click", "control": "7"},
    {**APP, "action": "observe"},
    {**APP, "activity": "game", "action": "scan", "application": "Chess"},
    {**APP, "activity": "music", "application": "Music", "source": "b" * 64},
    {"kind": "activity", "activity": "douyin", "action": "next"},
    {"kind": "explore", "url": "https://v.douyin.com/123456/"},
])
def test_sensitive_or_ambiguous_action_is_never_persistent(home, body):
    task = add(home, body)
    card = home_consent.describe(task)
    assert not card["persistent"] and "b" * 64 not in str(card)
    if body.get("control"):
        assert body["control"] in card["detail"]
    with pytest.raises(HTTPException, match="persistent_consent_denied"):
        answer(home, task)
    assert answer(home, task, "reject")["status"] == "cancelled"


def test_grant_cannot_override_current_app_or_origin_settings(home):
    home.configure(1, {
        "mac_execute": True, "mac_allowed_apps": ["Chess"], "source_allowed_hosts": ["example.com"]
    })
    for body in (POST, APP):
        task = add(home, body)
        with home.db.sessions() as s:
            assert not home_consent.describe(task, s)["persistent"]
        with pytest.raises(HTTPException) as exc:
            answer(home, task)
        assert exc.value.status_code == 403
    with home.db.sessions() as s:
        assert home_consent.grants(s) == []


def test_policy_and_host_changes_invalidate_card_and_grant(home, monkeypatch):
    answer(home, add(home))
    pending = add(home, POST)
    with monkeypatch.context() as changed:
        changed.setattr("fairy.home.machine_id", lambda: "another-host")
        with pytest.raises(HTTPException, match="home_machine_changed"):
            answer(home, pending, "allow_once")
        with home.db.sessions() as s:
            assert home_consent.grants(s) == []
    home.configure(1, {"mac_execute": True, "mac_allowed_apps": ["Calculator"]})
    with pytest.raises(HTTPException, match="approval_expired"):
        answer(home, pending)
    with home.db.sessions() as s:
        assert home_consent.grants(s) == []
    assert add(home)["status"] == "awaiting_approval"
    assert home_tasks.tick(home)["code"] == "home_preferences_changed"


def test_granted_jobs_still_go_through_the_desktop_receipt_and_idle_check(home, monkeypatch):
    answer(home, add(home))
    reused = add(home)
    performed = Mock(return_value={"verification": "foreground_verified", "application": "Calculator"})
    monkeypatch.setattr(home, "_perform", performed)
    assert home_tasks.tick(home)["status"] == "completed"
    monkeypatch.setattr(home_tasks, "desktop_idle", lambda: False)
    blocked = home_tasks.tick(home)
    assert blocked["id"] == reused["id"] and blocked["code"] == "desktop_busy"
    performed.assert_called_once()
    with home.db.tx() as s:
        row = s.get(Record, reused["id"])
        assert home_tasks.requeue(home.db, s, row)["status"] == "awaiting_approval"


def test_revoked_before_dispatch_and_manual_approval_are_independent(home, monkeypatch):
    once = add(home)
    answer(home, add(home))
    original = home.run
    performed = Mock()
    monkeypatch.setattr(home, "_perform", performed)

    def revoke_before_dispatch(*args, **kwargs):
        with home.db.tx() as s:
            home_consent.fence(home.db, s)
        return original(*args, **kwargs)

    monkeypatch.setattr(home, "run", revoke_before_dispatch)
    assert home_tasks.tick(home)["status"] == "blocked"
    performed.assert_not_called()
    assert home_tasks._control(home, once["id"], "approve", once["revision"])["status"] == "queued"


def test_unknown_result_prevents_replay_and_suspends_existing_grant(home, monkeypatch):
    answer(home, add(home))
    add(home)
    step = Mock(side_effect=RuntimeError("unconfirmed desktop effect"))
    monkeypatch.setattr(home_tasks, "_step", step)
    unknown = home_tasks.tick(home)
    assert unknown["status"] == "unknown"
    assert home_tasks.tick(home) is None
    step.assert_called_once()
    assert add(home)["status"] == "awaiting_approval"
    with pytest.raises(HTTPException, match="task_transition_denied"):
        answer(home, unknown)
    with home.db.tx() as s, pytest.raises(HTTPException, match="task_transition_denied"):
        home_tasks.requeue(home.db, s, s.get(Record, unknown["id"]))


@pytest.mark.parametrize("code", [
    "payment_required", "registration_required", "verification_required", "subscription_required",
])
def test_sensitive_gate_suspends_previously_safe_permission(home, monkeypatch, code):
    answer(home, add(home, POST))
    monkeypatch.setattr(home_tasks, "_step", lambda *_: {"status": "blocked", "code": code})
    assert home_tasks.tick(home)["status"] == "blocked"
    assert add(home, POST)["status"] == "awaiting_approval"


def test_retry_after_help_rechecks_policy_and_requires_fresh_consent(home, monkeypatch):
    answer(home, add(home))
    monkeypatch.setattr(home_tasks, "_step", lambda *_: {"status": "blocked", "code": "login_required"})
    blocked = home_tasks.tick(home)
    with home.db.tx() as s:
        assert home_consent.grants(s) == []
        task = home_tasks.requeue(home.db, s, s.get(Record, blocked["id"]))
        assert task["status"] == "awaiting_approval"
    assert not home_consent.describe(answer(home, task, "allow_once"))["persistent"]
    blocked = home_tasks.tick(home)
    home.configure(1, {"mac_execute": True, "mac_allowed_apps": ["Calculator"]})
    with home.db.tx() as s, pytest.raises(HTTPException, match="home_preferences_changed"):
        home_tasks.requeue(home.db, s, s.get(Record, blocked["id"]))
