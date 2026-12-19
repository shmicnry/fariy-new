"""Owner-driven help, read-only checks and task handoff on an isolated store."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

from fairy import home_requests as requests
from fairy import home, home_tasks, initiative
from tests.test_home import action, setup


def inbox(client):
    return client.get("/v2/home/requests").raise_for_status().json()


def respond(client, item, choice, **extra):
    return client.post(
        f"/v2/home/requests/{item['id']}/respond",
        json={"revision": item["revision"], "choice": choice, **extra},
    )


def issue(app, client, code="login_required", activity="douyin"):
    with app.state.db.tx() as s:
        home.ask(app.state.db, s, activity, code)
    return inbox(client)["items"][0]


def test_missing_video_offers_only_resource_actions_and_rechecks_revision(owner_app):
    app, client = owner_app
    setup(client, activities=["video"])
    item = issue(app, client, "home_source_unavailable", "video")
    assert item["category"] == "resource"
    assert [a["choice"] for a in item["actions"]] == ["check", "snooze", "reject"]
    assert "视频" in item["message"] and "书房" not in item["detail"]
    assert respond(client, item, "allow_once").status_code == 409
    later = respond(client, item, "snooze").raise_for_status().json()
    assert [a["choice"] for a in later["actions"]] == ["reopen"]
    assert respond(client, item, "check").status_code == 409
    current = respond(client, later, "reopen").raise_for_status().json()
    assert current["id"] == item["id"] and current["status"] == "pending"


def test_account_never_collects_credentials(owner_app):
    app, client = owner_app
    setup(client, activities=["douyin"], desktop_enabled=True)
    item = issue(app, client)
    assert item["category"] == "account" and item["status"] == "pending"
    assert item == issue(app, client)
    assert inbox(client)["pending_count"] == 1
    assert respond(client, item, "handled", password="sentinel-secret").status_code == 422
    assert respond(client, item, "select", option="sentinel-secret").status_code == 422
    assert respond(client, item, "allow_always").status_code == 409
    assert "sentinel-secret" not in str(inbox(client))
    assert client.get("/v2/home/requests", headers={"Authorization": "Bearer wrong"}).status_code == 401
    later = respond(client, item, "snooze").raise_for_status().json()
    assert later["status"] == "snoozed" and inbox(client)["pending_count"] == 0
    assert respond(client, item, "reject").status_code == 409
    new = respond(client, later, "reopen").raise_for_status().json()
    rejected = respond(client, new, "reject").raise_for_status().json()
    assert rejected["status"] == "rejected"
    assert issue(app, client) == rejected
    assert not client.get("/v2/home/status").json()["help"]
    assert respond(client, rejected, "reopen").json()["status"] == "pending"


def enqueue(client, key="t", **fields):
    return client.post("/v2/home/tasks", json={"kind": "activity", **fields},
                       headers={"Idempotency-Key": key}).raise_for_status().json()


def state(client, task):
    return client.get("/v2/home/tasks/" + task["id"]).raise_for_status().json()["status"]


def test_atomic_scoped_grant_revoke_and_legacy_fence(owner_app):
    app, client = owner_app
    setup(client, activities=["desktop"], desktop_enabled=True)
    app.state.home.configure(0, {"mac_execute": True, "mac_allowed_apps": ["Calculator"]})
    spec = dict(activity="desktop", action="open", application="Calculator")
    first = enqueue(client, **spec)
    ticket, = inbox(client)["items"]
    assert ticket["category"] == "permission" and ticket["task_id"] == first["id"]
    assert {a["choice"] for a in ticket["actions"]} == {"allow_once", "allow_always", "snooze", "reject"}
    with ThreadPoolExecutor(2) as p:
        answers = list(p.map(lambda _: respond(client, ticket, "allow_always"), range(2)))
    assert sorted(r.status_code for r in answers) == [200, 409]
    assert state(client, first) == "queued"
    assert "排队" in inbox(client)["items"][0]["outcome"]
    grant, = inbox(client)["grants"]
    second = enqueue(client, key="again", **spec)
    assert second["status"] == "queued"
    assert enqueue(client, key="other", **{**spec, "action": "observe"})["status"] == "awaiting_approval"
    url = "/v2/home/grants/" + grant["id"] + "/revoke"
    assert client.post(url, json={"revision": grant["revision"] + 1}).status_code == 409
    assert client.post(url, json={"revision": grant["revision"]}).json() == {"ok": True}
    assert not inbox(client)["grants"] and state(client, second) == "paused"
    assert enqueue(client, key="after", **spec)["status"] == "awaiting_approval"


def test_due_and_cancelled_authorizations_do_not_apply(owner_app, monkeypatch):
    app, client = owner_app
    setup(client, activities=["game"], desktop_enabled=True)
    task = enqueue(client, activity="game", action="open", application="Chess")
    item, = inbox(client)["items"]
    after = datetime.fromisoformat(item["expires_at"]) + timedelta(seconds=1)
    monkeypatch.setattr(requests, "_now", lambda: after)
    expired = inbox(client)["items"][0]
    assert expired["status"] == "expired"
    assert respond(client, item, "allow_once").status_code == 409
    url = "/v2/home/tasks/" + task["id"]
    assert client.post(url + "/approve", json={"revision": task["revision"]}).status_code == 409
    new = respond(client, expired, "reopen").json()
    assert new["status"] == "pending"
    assert client.post(url + "/cancel", json={"revision": task["revision"]}).is_success
    assert respond(client, new, "allow_once").status_code == 409
    assert inbox(client)["pending_count"] == 0
    assert not inbox(client)["grants"]


def test_shelf_worker_recovers_only_original_blocked_task(owner_app, tmp_path):
    app, client = owner_app
    setup(client, activities=["read"], autonomous=True)
    task = enqueue(client, activity="read")
    assert home_tasks.tick(app.state.home)["status"] == "blocked"
    item, = inbox(client)["items"]
    assert item["task_id"] == task["id"] and item["category"] == "resource"
    assert client.post("/v2/home/help/" + item["id"] + "/resolve").status_code == 409
    failed = respond(client, item, "check").raise_for_status().json()
    assert failed["status"] == "pending" and "暂未" in failed["outcome"]
    assert state(client, task) == "blocked"
    shelf = tmp_path / "state" / "fairy" / "书房"
    (shelf / "private-name.md").write_text("进入书房后，我开始读今天的新书。")
    assert app.state.home.tick()["status"] == "completed"
    result, = inbox(client)["items"]
    assert "已完成" in result["outcome"] and result["status"] == "resolved"
    assert "private-name" not in str(result)
    assert respond(client, failed, "check").status_code == 409
    assert home_tasks.tick(app.state.home) is None


def test_read_only_login_probe_and_fresh_approval(owner_app, monkeypatch):
    from fastapi import HTTPException

    app, client = owner_app
    setup(client, activities=["douyin"], desktop_enabled=True)
    monkeypatch.setattr(home_tasks, "desktop_idle", lambda: True)

    def blocked(*args):
        raise HTTPException(409, "login_required")

    monkeypatch.setattr(app.state.home, "_perform", blocked)
    task = enqueue(client, activity="douyin", action="open", application="Safari")
    auth, = inbox(client)["items"]
    assert respond(client, auth, "allow_once").json()["status"] == "resolved"
    assert home_tasks.tick(app.state.home)["status"] == "blocked"
    card = inbox(client)["items"][0]
    select = respond(client, card, "select", option="login").raise_for_status().json()
    assert not select["options"] and "前台" in select["outcome"]
    calls = []

    def observe(self, activity, operation, **options):
        calls.append((activity, operation, options))
        return {"verification": "foreground_observed", "focus_verified": True,
                "post_id": "42" if len(calls) > 1 else "", "observation": "private-label"}

    monkeypatch.setattr(home.HomeDesktop, "perform", observe)
    monkeypatch.setattr(home, "resources", lambda *_: {"gui": True})
    failed = respond(client, select, "check").json()
    assert failed["status"] == "pending"
    verified = respond(client, failed, "check").raise_for_status().json()
    assert verified["status"] == "resolved" and "重新授权" in verified["outcome"]
    assert calls == [("douyin", "observe", {"application": "Safari"})] * 2
    assert state(client, task) == "awaiting_approval"
    assert "private-label" not in str(inbox(client))
    assert home_tasks.tick(app.state.home) is None
    approval = inbox(client)["items"][0]
    assert approval["id"] != auth["id"]
    assert respond(client, approval, "reject").json()["status"] == "rejected"
    assert state(client, task) == "cancelled"


def test_probe_revalidates_after_owner_stops(owner_app, monkeypatch):
    from fairy import home_request_checks

    app, client = owner_app
    setup(client, activities=["game"])
    item = issue(app, client, "resource_low", "game")

    def stop(service, data):
        service.stop()
        return True

    monkeypatch.setattr(home_request_checks, "probe", stop)
    assert respond(client, item, "check").status_code == 409
    assert inbox(client) == {"items": [], "grants": [], "pending_count": 0}


def test_sensitive_and_uncertain_operations_are_manual_only(owner_app):
    app, client = owner_app
    setup(client, activities=["game"])
    for code, category in (("subscription_required", "payment"), ("ffmpeg_unavailable", "software"),
                           ("outcome_unknown", "guidance")):
        card = issue(app, client, code, "game")
        assert card["category"] == category
        assert respond(client, card, "check").status_code == 409
        assert respond(client, card, "allow_once").status_code == 409
        result = respond(client, card, "handled").raise_for_status().json()
        assert result["status"] == "resolved" and "未自动" in result["outcome"]
    assert not inbox(client)["grants"]


def test_rejected_independent_ticket_does_not_swallow_a_new_task(owner_app):
    app, client = owner_app
    setup(client, activities=["read"])
    assert action(client, key="one", activity="read").json()["status"] == "blocked"
    old = inbox(client)["items"][0]
    respond(client, old, "reject").raise_for_status()
    task = enqueue(client, activity="read")
    assert home_tasks.tick(app.state.home)["status"] == "blocked"
    current, prior = inbox(client)["items"]
    assert current["task_id"] == task["id"] and current["status"] == "pending"
    assert prior["id"] == old["id"] and prior["status"] == "rejected"
    assert not prior["task_id"]
    assert respond(client, current, "reject").is_success
    assert inbox(client)["pending_count"] == 0


def test_real_initiative_delivery_is_scoped_and_stops_after_rejection(owner_app, monkeypatch):
    app, client = owner_app
    db = app.state.db
    now = datetime.now(UTC).replace(hour=4, minute=10)
    monkeypatch.setattr(requests, "_now", lambda: now)
    setup(client, activities=["game"], desktop_enabled=True)
    with db.tx() as s:
        words = "今天想看一场音乐会"
        ev = db.add(s, "owner", "evidence", {"speaker": "owner", "source_type": "user_statement", "text": words})
        turn = db.add(s, "owner", "turn", {
            "text": words, "reply": "好", "owner_chat": True, "session_id": "legacy",
            "evidence_id": ev.id, "source_ids": [ev.id],
        }, "completed")
        turn.created_at = (now - timedelta(hours=2)).isoformat()
    enqueue(client, activity="game", action="open", application="Chess")
    card, = inbox(client)["items"]
    assert not initiative.publish_due(db, now)
    initiative.set_preferences(db, enabled=True)
    tid = initiative.publish_due(db, now)
    assert tid
    result, = client.get("/v2/initiative/messages").raise_for_status().json()
    assert result["help_id"] == result["source_id"] == card["id"]
    assert "Chess" not in str(result)
    assert not initiative.publish_due(db, now + timedelta(hours=1))
    later = respond(client, card, "snooze").raise_for_status().json()
    assert not initiative.feed(db)

    def history_links():
        timeline = client.get("/v2/conversation/messages").raise_for_status().json()["messages"]
        history = client.get("/v2/sessions/legacy/messages").raise_for_status().json()
        for rows in (timeline, history):
            assert all(not m.get("help_id") for m in rows if m["turn_id"] == turn.id)
            message, = (m for m in rows if m["turn_id"] == tid and m["role"] == "assistant")
            assert message.get("help_id") == card["id"]
            assert "actions" not in message and "model_route" not in message

    history_links()
    assert not initiative.publish_due(db, now + timedelta(minutes=59))
    now += timedelta(hours=1, minutes=1)
    assert inbox(client)["items"][0]["status"] == "pending"
    history_links()
    assert initiative.publish_due(db, now)
    fresh, = initiative.feed(db)
    assert fresh["turn_id"] != tid and fresh["source_id"] == card["id"]
    assert respond(client, later, "reject").is_success
    assert not client.get("/v2/initiative/messages").json()
    history_links()
    with db.sessions() as s:
        assert not initiative.deliverable(s, tid, now=now)


def test_history_help_only_links_an_owner_request_referenced_by_the_turn(owner_app):
    app, client = owner_app
    db = app.state.db
    with db.tx() as s:
        for scope, kind, status, referenced in (
            ("push_private", "home_help", "active", True),
            ("owner", "home_help", "deleted", True),
            ("owner", "home_task", "active", True),
            ("owner", "home_request", "active", False),
        ):
            target = db.add(s, scope, kind, {}, status)
            db.add(s, "owner", "turn", {
                "text": "", "hidden_roles": ["user"], "reply": "我想看视频",
                "source_ids": [target.id] if referenced else [],
                "model_route": {"provider": "initiative", "trigger": "home_help", "source_id": target.id},
            }, "completed")
    rows = client.get("/v2/conversation/messages").raise_for_status().json()["messages"]
    assert len(rows) == 4 and all(m["help_id"] is None for m in rows)


def test_local_conversation_can_explain_help_without_applying_it(owner_app):
    from tests.test_chat_douyin import send

    app, client = owner_app
    setup(client, activities=["game"])
    card = issue(app, client, "accessibility_permission_required", "game")
    answer = send(client, "你会主动找我要权限吗？")
    assert "求助与授权" in answer["reply"] and "密码" in answer["reply"]
    assert "1 项" in send(client, "有什么需要我帮忙的吗？")["reply"]
    assert inbox(client)["items"] == [card]
    assert app.state.home.status()["preferences"]["enabled"]


def test_isolated_browser_gate_never_reuses_login_info(owner_app, monkeypatch):
    from fairy import link_fetch
    from tests.test_chat_douyin import PAGE, send

    app, client = owner_app
    setup(client, activities=["douyin"], desktop_enabled=True)
    monkeypatch.setattr(link_fetch, "fetch_text", lambda *_: "登录后查看")
    send(client, "你看这个 " + PAGE)
    send(client, "你看这个 " + PAGE)
    card, = inbox(client)["items"]
    assert card["category"] == "account" and "隔离" in card["detail"]
    # The sample video number can also occur in a random UUID or timestamp.
    content = {k: v for k, v in card.items() if k not in {"id", "created_at", "expires_at"}}
    assert "123" not in str(content) and "check" not in {a["choice"] for a in card["actions"]}
    assert not card["options"]
    assert respond(client, card, "select", option="register").status_code == 409
    with app.state.db.sessions() as s:
        assert not requests.blockers(s)


def test_host_switch_and_unverified_bridge_deny_access(owner_app, monkeypatch):
    app, client = owner_app
    setup(client, activities=["game"], desktop_enabled=True)
    item = issue(app, client, "accessibility_permission_required", "game")
    flag = "unknown_not_probed"
    monkeypatch.setattr(home.MacBridge, "status", lambda *_: {"accessibility_permission": flag})
    pending = respond(client, item, "check").json()
    assert pending["status"] == "pending"
    with monkeypatch.context() as changed:
        changed.setattr(home, "machine_id", lambda: "unrelated")
        assert not inbox(client)["items"]
        assert respond(client, pending, "check").status_code == 409
    flag = True
    assert respond(client, pending, "check").json()["status"] == "resolved"


def test_material_failure_keeps_destination_and_no_permission_hint(owner_app):
    app, c = owner_app
    setup(c, activities=["music"])
    item = issue(app, c, "home_source_unavailable", "music")
    failed = respond(c, item, "check").raise_for_status().json()
    assert "音乐" in failed["outcome"] and "上面" not in failed["outcome"]
    assert "MP3" in failed["detail"] and "权限" not in failed["title"]
    assert failed["status"] == "pending"
