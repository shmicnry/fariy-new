"""Owner API, background experiments, live routing and rollback use a disposable DB."""
import json
from datetime import datetime

import pytest

from fairy import growth, growth_lab
from fairy.store import Record
from tests.test_chat_todos import send, dispatch_at

API = "/v2/evolution/growth"
WORDS = "明天下午三点开会，到点叫我一下"


def get(client):
    return client.get(API).raise_for_status().json()


def only(client):
    task, = get(client)["tasks"]
    return task


def mode(client, value):
    body = {"mode": value, "revision": get(client)["revision"]}
    client.post(API + "/mode", json=body).raise_for_status()


def action(client, task, name, code=200):
    response = client.post(f"{API}/{task['id']}/{name}", json={"revision": task["revision"]})
    assert response.status_code == code, response.text


def test_registry_and_permissions(owner_app):
    _, client = owner_app
    data = get(client)
    assert data["mode"] == "review" and data["tasks"] == []
    assert {a["key"] for a in data["capabilities"] if a["available"]} >= {"cards", "reminders"}
    assert "审核" in send(client, "你能自己进化吗？")["reply"]
    body = {"revision": data["revision"], "mode": "observe"}
    assert client.post(API + "/mode", json={**body, "code": "open()"}).status_code == 422
    client.post(API + "/mode", json=body).raise_for_status()
    assert client.post(API + "/mode", json=body).status_code == 409
    device = client.post("/v2/devices", json={"name": "paired"},
                         headers={"Idempotency-Key": "pair"}).raise_for_status().json()
    headers = {"Authorization": "Bearer " + device["token"]}
    for url in (API, "/api/v1/evolution/growth", "/v2/evolution/experiments"):
        assert client.get(url, headers=headers).status_code == 403
    assert client.post(API + "/mode", json=body, headers=headers).status_code == 403
    client.post("/v2/turns", json={"text": WORDS}, headers={**headers, "Idempotency-Key": "xx"})
    assert not get(client)["tasks"]


def test_owner_review_actual_effect_delivery_and_rollback(owner_app, monkeypatch):
    app, client = owner_app
    first = send(client, WORDS, "first")
    assert "还没" in first["reply"] and "确认" in first["reply"]
    assert send(client, WORDS, "first")["id"] == first["id"]
    t = only(client)
    assert t["status"] == "queued" and t["occurrences"] == 1 and "开会" not in json.dumps(t, ensure_ascii=False)
    action(client, t, "approve", 409)
    growth.cycle(app.state.db)
    tested = only(client)
    assert tested["status"] == "review" and not tested["runtime_changed"]
    assert tested["passed"] == tested["total"] > 0 and "diff --git" in tested["diff"]
    assert set(tested["actions"]) >= {"approve", "reject"}
    assert client.get("/v2/cards").json() == []
    action(client, t, "approve", 409)
    action(client, tested, "approve")
    assert only(client)["runtime_changed"]
    assert client.get("/v2/cards").json() == []
    created = send(client, WORDS, "next")
    assert created["reminder"]["state"] == "created"
    assert send(client, WORDS, "next")["id"] == created["id"]
    card, = client.get("/v2/cards").json()
    assert card["title"] == "开会" and "15:00" in card["remind_at"]
    assert dispatch_at(app, monkeypatch, datetime.fromisoformat(card["remind_at"])) == [card["id"]]
    action(client, only(client), "rollback")
    assert send(client, WORDS)["reminder"]["state"] == "pending"
    assert len(client.get("/v2/cards").json()) == 1
    growth.cycle(app.state.db)
    assert only(client)["status"] == "rolled_back"


def test_first_use_can_confirm_without_adopting_a_rule(owner_app):
    _, client = owner_app
    mode(client, "off")
    send(client, WORDS)
    assert client.get("/v2/cards").json() == []
    receipt = send(client, "确认")["reminder"]
    assert receipt["state"] == "created" and receipt["subtype"] == "reminder"
    assert client.get("/v2/cards").json()[0]["subtype"] == "reminder"
    assert len(client.get("/v2/cards").json()) == 1 and not get(client)["tasks"]


def test_observe_reject_and_disabled_modes(owner_app):
    app, client = owner_app
    mode(client, "observe")
    send(client, WORDS)
    send(client, "明天上午七点喝水，到点叫我一下")
    growth.cycle(app.state.db)
    t = only(client)
    assert t["status"] == "observed" and t["occurrences"] == 2
    action(client, t, "test")
    growth.cycle(app.state.db)
    assert only(client)["status"] == "review"
    action(client, only(client), "reject")
    mode(client, "auto")
    send(client, WORDS)
    growth.cycle(app.state.db)
    assert only(client)["status"] == "rejected"
    mode(client, "off")
    send(client, "明天上午九点交报告，到时通知我")
    assert only(client)["status"] == "rejected"


def test_auto_rechecks_source_and_no_execution_on_tamper(owner_app):
    app, client = owner_app
    mode(client, "auto")
    send(client, WORDS)
    growth.cycle(app.state.db)
    t = only(client)
    assert t["status"] == "active"
    with app.state.db.tx() as s:
        row = s.get(Record, t["id"])
        data = json.loads(row.payload)
        data["report"]["code"] = "raise SystemExit()"
        row.payload = json.dumps(data)
    assert send(client, WORDS)["reminder"]["state"] == "pending"
    assert only(client)["status"] == "rolled_back"
    assert client.get("/v2/cards").json() == []


def test_bad_build_and_paused_during_build(owner_app, monkeypatch):
    app, client = owner_app
    mode(client, "auto")
    send(client, WORDS)
    real = growth_lab.build
    monkeypatch.setattr(growth_lab, "build", lambda a: {**real(a), "ok": False})
    growth.cycle(app.state.db)
    t = only(client)
    assert t["status"] == "failed" and "approve" not in t["actions"]
    action(client, t, "test")

    def slow(alias):
        mode(client, "off")
        return real(alias)
    monkeypatch.setattr(growth_lab, "build", slow)
    growth.cycle(app.state.db)
    assert not only(client)["runtime_changed"]
    assert client.get("/v2/cards").json() == []


def test_turn_failure_and_false_claims_are_private(owner_app):
    app, client = owner_app
    svc = app.state.service
    turn = svc.start_turn("明天给我设置提醒，我要去私人甲地", "unique", owner_chat=True)
    result = svc.finish_turn(turn["id"], text="已为你设置好提醒。", metadata={"provider": "ollama"})
    assert "还没" in result["reply"] and "私人甲地" not in str(get(client))
    turn = svc.start_turn("私人乙地", "unique2", owner_chat=True)
    svc.finish_turn(turn["id"], error="model_failed")
    assert len(get(client)["tasks"]) == 2 and "私人乙地" not in str(get(client))
    assert client.get("/v2/cards").json() == []



def test_worker_records_private_artifacts_and_restore_stops_execution(owner_app, tmp_path, monkeypatch):
    from fairy import worker, storage_layout
    from scripts.fairy_home import _fence_tasks

    app, client = owner_app
    root = tmp_path / "home"
    storage_layout.create_v12(root)
    monkeypatch.setenv("FAIRY_DATA_ROOT", str(root))
    monkeypatch.setattr(worker, "home_cycle", lambda *a, **kw: True)
    mode(client, "auto")
    send(client, WORDS)
    assert worker.background_cycle(app.state.db, app.state.worker_state_dir)
    assert only(client)["runtime_changed"]
    assert client.get("/v2/cards").json() == []
    folder = root / "workspace/evolution"
    files = list(folder.glob("*/current.json"))
    assert {p.parent.name for p in files} >= {"capabilities", "patches", "tests", "releases", "reflections", "lessons"}
    for path in files:
        assert path.stat().st_mode & 0o777 == 0o600
        assert WORDS not in path.read_text()
    assert "diff --git" in (folder / "patches/current.json").read_text()
    with app.state.db.tx() as s:
        _fence_tasks(app.state.db, s)
    assert get(client)["mode"] == "off" and only(client)["status"] == "rolled_back"
    assert send(client, WORDS)["reminder"]["state"] == "pending"


def test_projection_cannot_cross_a_link(owner_app, tmp_path):
    from fairy import growth_storage

    app, client = owner_app
    send(client, WORDS)
    folder = tmp_path / "export/fairy/evolution"
    folder.mkdir(parents=True)
    target = tmp_path / "other"
    target.mkdir()
    (folder / "patches").symlink_to(target)
    with pytest.raises(OSError):
        growth_storage.sync(app.state.db, tmp_path / "export")
    assert not list(target.iterdir())


def test_failed_persistence_rolls_back_entire_batch(owner_app, monkeypatch):
    app, client = owner_app
    svc = app.state.service
    real = svc._add_card

    def wrong(s, payload):
        return real(s, dict(payload, title="错误事项"))
    monkeypatch.setattr(svc, "_add_card", wrong)
    result = send(client, "明天上午九点开会，下午三点交报告，记得提醒我")
    assert "未建卡" in result["reply"] and not result.get("reminder")
    assert client.get("/v2/cards").json() == []
    assert only(client)["status"] == "queued"


def test_manual_retest_in_auto_and_read_only_general_draft(owner_app, monkeypatch):
    from fairy import growth_developer

    app, client = owner_app
    mode(client, "auto")
    send(client, WORDS)
    action(client, only(client), "reject")
    action(client, only(client), "test")
    growth.cycle(app.state.db)
    rule = only(client)
    assert rule["status"] == "review" and rule["kind"] == "rule"
    monkeypatch.setattr(growth_developer, "build", lambda *_: dict(
        ok=True, passed=2, total=2, diff="diff --git a/code b/code", summary="静态检查通过。"))
    svc = app.state.service
    turn = svc.start_turn("一般对话", "test", owner_chat=True)
    svc.finish_turn(turn["id"], error="model_failed")
    growth.cycle(app.state.db)
    draft, = [t for t in get(client)["tasks"] if t["kind"] == "draft"]
    assert draft["status"] == "review" and "approve" not in draft["actions"]
    assert not draft["runtime_changed"]
    action(client, draft, "approve", 409)
    assert client.get("/v2/cards").json() == []


def test_rollback_on_health_failure_and_other_alias_untouched(owner_app, monkeypatch):
    app, client = owner_app
    mode(client, "auto")
    send(client, WORDS)
    other = "明天上午九点交报告，到时通知我"
    send(client, other)
    growth.cycle(app.state.db)
    growth.cycle(app.state.db)
    assert all(t["runtime_changed"] for t in get(client)["tasks"])
    original = growth_lab.normalize
    monkeypatch.setattr(growth_lab, "normalize", lambda t, a: t if a == "到点叫我一下" else original(t, a))
    growth.cycle(app.state.db)
    assert {t["status"] for t in get(client)["tasks"]} == {"active", "rolled_back"}
    assert send(client, other)["reminder"]["state"] == "created"
    mode(client, "off")
    assert all(not t["runtime_changed"] for t in get(client)["tasks"])
    assert len(client.get("/v2/cards").json()) == 1


@pytest.mark.parametrize("request_text", [
    "我下周开会，到时候提醒我一声", "帮我设个提醒，我下周开会", "下周有个培训，到点通知我",
])
def test_unrecognized_request_asks_for_time_before_model(owner_app, request_text):
    _, client = owner_app
    answer = send(client, request_text)
    assert answer["model_route"]["provider"] == "reminders"
    assert "还没" in answer["reply"] and answer["reminder"]["state"] == "needs_clarification"
    assert not client.get("/v2/cards").json()
    assert only(client)["kind"] == "draft"


@pytest.mark.parametrize("reply", ["好，到时候提醒你。", "已经记好了，到时候通知你。", "我无法在指定时间主动发消息。"])
def test_unverified_fallback_cannot_promise_or_deny_owner_capability(reply):
    from fairy import growth_chat
    text, issue = growth_chat.guard("我下周开会，到时候提醒我一声", reply)
    assert issue == "missing_receipt" and "还没" in text


def test_no_false_denial_for_a_colloquial_reminder_request():
    from fairy import growth_chat
    text, issue = growth_chat.guard("你不应该帮我建个提醒吗", "我没有设提醒的能力")
    assert issue == "missing_receipt" and "还没" in text


def test_card_mismatch_disables_live_rule_in_a_new_transaction(owner_app, monkeypatch):
    app, client = owner_app
    mode(client, "auto")
    send(client, WORDS)
    growth.cycle(app.state.db)
    assert only(client)["runtime_changed"]
    svc = app.state.service
    create = svc._add_card
    monkeypatch.setattr(svc, "_add_card", lambda s, payload: create(s, dict(payload, remind_at=None)))
    failed = send(client, WORDS)
    assert "未建卡" in failed["reply"] and not failed.get("reminder")
    assert not client.get("/v2/cards").json()
    rule, = [t for t in get(client)["tasks"] if t["kind"] == "rule"]
    assert rule["status"] == "rolled_back"
    assert send(client, WORDS)["reminder"]["state"] == "pending"


def test_stale_lease_does_not_release_or_replace_a_new_review(owner_app):
    app, client = owner_app
    send(client, WORDS)
    db = app.state.db
    claimed = growth._claim(db)
    assert claimed and not growth._claim(db)
    with db.tx() as s:
        row = s.get(Record, claimed[0])
        data = json.loads(row.payload)
        data["started"] = "2001-01-01T00:00:00+00:00"
        row.payload = json.dumps(data)
    growth.cycle(db)
    assert only(client)["status"] == "failed"
    assert not client.get("/v2/cards").json()
