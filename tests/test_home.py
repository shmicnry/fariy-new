"""Home policy, scheduling, cross-session study, and desktop evidence."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from fairy import initiative
from fairy.store import Record, view
from fastapi import HTTPException
from sqlalchemy import select

NOON = datetime(2026, 12, 12, 4, tzinfo=UTC)


def setup(client, **options):
    settings = client.get("/v2/home/status").raise_for_status().json()["preferences"]
    settings.update(enabled=True)
    settings.update(options)
    return client.put("/v2/home/preferences", json=settings).raise_for_status().json()


def action(client, key="a", **fields):
    return client.post("/v2/home/actions", json=fields, headers={"Idempotency-Key": key})


def test_home_opt_in_idempotent_pause_and_guard(owner_app, tmp_path):
    _app, client = owner_app
    status = client.get("/v2/home/status").raise_for_status().json()
    assert status["preferences"]["enabled"] is False
    assert not (tmp_path / "state" / "fairy").exists()
    assert action(client, activity="game").status_code == 409
    settings = setup(client, activities=["game"])
    assert settings["revision"] == 1
    assert (tmp_path / "state" / "fairy" / "书房").is_dir()
    assert client.put("/v2/home/preferences", json={**settings, "revision": 0}).status_code == 409
    assert action(client, activity="game", action="shell").status_code == 422
    assert action(client, activity="desktop", application="Terminal").status_code == 403
    one = action(client, activity="game").raise_for_status().json()
    assert one["status"] == "completed" and one["game"]["moves"] > 0
    assert one["lesson"] == one["game"]["lesson"]["summary"]
    assert one["game"]["score"] > 0 and one["verification"] == "game_finished"
    assert one["id"] == action(client, activity="game").json()["id"]
    assert action(client, activity="game", action="open").status_code == 409
    status = client.get("/v2/home/status").json()
    assert len(status["recent"]) == 1
    assert status["preferences"]["desktop_enabled"] is False
    assert client.post("/v2/home/stop").raise_for_status().json()["enabled"] is False
    assert action(client, key="b", activity="game").status_code == 409
    assert client.get("/v2/home/status", headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_home_idle_uses_preferences_not_visit_counts_and_respects_pause(owner_app):
    from fairy.home import HomeService

    app, client = owner_app
    home = HomeService(app.state.db)
    assert home.tick(NOON) is None
    setup(
        client,
        autonomous=True,
        activities=["game", "read"],
        interests={"game": 5, "read": 1},
        daily_limit=1,
        interval_minutes=30,
    )
    assert home.tick(NOON - timedelta(hours=11)) is None  # Shanghai 01:00
    first = home.tick(NOON)
    assert first["activity"] == "game" and first["autonomous"] and first["reason"]
    assert home.tick(NOON + timedelta(minutes=60)) is None
    assert home.tick(NOON + timedelta(days=1))["activity"] == "game"
    client.post("/v2/home/stop").raise_for_status()
    assert home.tick(NOON + timedelta(days=2)) is None


def test_home_account_request_no_secrets_no_repeat(owner_app, monkeypatch):
    from fairy.home import HomeService

    app, client = owner_app
    db = app.state.db
    setup(client, desktop_enabled=True, activities=["douyin"], autonomous=True)
    home = HomeService(db)
    monkeypatch.setattr("fairy.home.desktop_idle", lambda: True)
    calls = []

    def require_login(*args, **kwargs):
        calls.append(1)
        raise HTTPException(409, "login_required")

    monkeypatch.setattr(HomeService, "_perform", require_login)
    with db.tx() as s:
        words = "今天想看一场音乐会"
        ev = db.add(
            s, "owner", "evidence", {"speaker": "owner", "source_type": "user_statement", "text": words}
        )
        origin = db.add(
            s,
            "owner",
            "turn",
            {
                "text": words,
                "reply": "好",
                "owner_chat": True,
                "session_id": "legacy",
                "evidence_id": ev.id,
                "source_ids": [ev.id],
            },
            "completed",
        )
        origin.created_at = (NOON - timedelta(hours=2)).isoformat()
    assert home.tick(NOON)["status"] == "blocked"
    assert home.tick(NOON + timedelta(hours=2)) is None and len(calls) == 1
    (item,) = client.get("/v2/home/status").json()["help"]
    assert item["code"] == "login_required" and "抖音" in item["message"]
    assert not initiative.publish_due(db, NOON)
    initiative.set_preferences(db, enabled=True)
    sent = initiative.publish_due(db, NOON + timedelta(minutes=1))
    assert sent and initiative.feed(db)[0]["trigger"] == "home_help"
    assert not initiative.publish_due(db, NOON + timedelta(minutes=2))
    client.post("/v2/home/help/" + item["id"] + "/resolve").raise_for_status()
    with db.sessions() as s:
        assert not initiative.deliverable(s, sent, now=NOON + timedelta(minutes=3))
    assert client.get("/v2/home/status").json()["help"] == []


def test_home_restarts_never_repeat_uncertain_input(owner_app, monkeypatch):
    from fairy.home import HomeService

    app, client = owner_app
    setup(client, desktop_enabled=True, activities=["douyin"], autonomous=True)
    with app.state.db.tx() as s:
        row = app.state.db.add(
            s,
            "owner",
            "home_activity",
            {"activity": "douyin", "action": "next", "autonomous": True, "reason": "test"},
            "running",
        )
        row.created_at = (NOON - timedelta(hours=1)).isoformat()
        rid = row.id

    def never(*args, **kwargs):
        pytest.fail("unknown result was replayed")

    monkeypatch.setattr(HomeService, "_perform", never)
    HomeService(app.state.db).tick(NOON)
    result = client.get("/v2/home/status").json()
    assert result["recent"][0]["id"] == rid and result["recent"][0]["status"] == "unknown"
    assert result["help"][0]["code"] == "outcome_unknown"


def test_home_machine_change_and_explicit_command(owner_app, monkeypatch):
    from fairy import home

    _app, client = owner_app
    setup(client, activities=["game"], temperament="playful")

    def chat(text, key):
        return (
            client.post("/v2/turns", json={"text": text}, headers={"Idempotency-Key": key})
            .raise_for_status()
            .json()
        )

    reply = chat("在家玩一局游戏", "game1")
    assert "得分" in reply["reply"] and reply["model_route"]["provider"] == "home"
    assert "得分" in chat("你刚才在家做了什么？", "game2")["reply"]
    monkeypatch.setattr(home, "machine_id", lambda: "changed")
    assert not client.get("/v2/home/status").json()["same_machine"]
    assert action(client, activity="game").status_code == 409
    chat("停止居家活动", "stop")
    assert not client.get("/v2/home/status").json()["preferences"]["enabled"]


def test_home_library_search_late_source_and_revocation(owner_app):
    _app, client = owner_app
    setup(client)

    def put(words):
        return (
            client.post("/v2/home/knowledge", json={"text": words, "title": "随记"})
            .raise_for_status()
            .json()
        )

    def search():
        return (
            client.post("/v2/home/search", json={"query": "怎么修复海棠记录"})
            .raise_for_status()
            .json()["results"]
        )

    first = put("普通笔记。" * 23800 + "\n海棠记录的修复方案是找到春天。")
    assert first["version"] == 1 and "text" not in first
    assert search()[0]["id"] == first["id"] and "春天" in search()[0]["quote"]
    assert put("普通笔记。" * 23800 + "\n海棠记录的修复方案是找到春天。")["id"] == first["id"]
    second = put("海棠记录的修复方案已改成等待秋天。")
    assert second["version"] == 2 and all(r["id"] == second["id"] for r in search())
    reply = client.post(
        "/v2/turns", json={"text": "查我的知识库 海棠记录"}, headers={"Idempotency-Key": "ask"}
    ).json()
    assert "秋天" in reply["reply"] and "随记" in reply["reply"]
    client.delete("/v2/home/knowledge/" + second["id"]).raise_for_status()
    assert search() == []
    assert not client.get("/v2/learning/courses").json()


def test_home_respects_owner_scope_and_worker_once(owner_app, monkeypatch):
    import sys
    import threading

    from fairy import worker
    from fairy.home import HomeService

    app, client = owner_app
    device = client.post(
        "/v2/devices", json={"name": "visitor"}, headers={"Idempotency-Key": "d"}
    ).json()
    headers = {"Authorization": "Bearer " + device["token"]}
    assert client.get("/v2/home/status", headers=headers).status_code == 403
    assert (
        client.put(
            "/v2/config",
            headers=headers,
            json={"revision": 0, "mac_execute": True, "mac_allowed_apps": ["Safari"]},
        ).status_code
        == 403
    )
    calls = []
    monkeypatch.setattr(HomeService, "tick", lambda self: calls.append(threading.current_thread().name))
    monkeypatch.setattr(sys, "argv", ["worker", "--once"])
    monkeypatch.setattr(worker, "Store", lambda *_: app.state.db)
    monkeypatch.setattr(worker.signal, "signal", lambda *args: None)
    monkeypatch.setenv("FAIRY_DATABASE_URL", "test-double")
    assert worker.main() == 0
    assert len(calls) == 1 and calls[0] != threading.current_thread().name


def test_upload_and_withdraw_clears_old_reading_and_reply(owner_app):
    from fairy.service import Service

    app, client = owner_app
    setup(client)
    path = "/v2/home/shelf/read"
    data = "红杉走廊在三楼。在家玩一局游戏".encode()
    assert client.post(path, params={"filename": "../日记.txt"}, content=data).status_code == 422
    assert client.post(path, params={"filename": "日记.txt"}, content=data).status_code == 200
    assert client.post(path, params={"filename": "日记.txt"}, content=data).status_code == 409
    (source,) = client.get("/v2/home/status").json()["sources"]
    receipt = action(client, activity="read", source=source["id"]).raise_for_status().json()
    assert receipt["verification"] == "text_extracted"
    client.post("/v2/home/actions/" + receipt["id"] + "/feedback", json={"score": 2}).raise_for_status()
    (kid,) = receipt["source_ids"]
    message = client.post(
        "/v2/turns", json={"text": "查我的知识库 红杉走廊"}, headers={"Idempotency-Key": "ref"}
    ).json()
    assert "在三楼" in message["reply"]
    context, _ = Service(app.state.db).model_context("推荐点别的", recalled=[])
    assert "在三楼" not in str(context)
    assert client.delete("/v2/home/knowledge/" + kid).status_code == 200
    state = client.get("/v2/home/status").json()
    assert len(state["recent"]) == 1 and "日记" not in str(state["recent"]) and not state["feedback"]
    with app.state.db.sessions() as s:
        assert "在三楼" not in str(view(s.get(Record, message["id"])))
    assert action(client, key="reread", activity="read").json()["status"] == "blocked"
    assert not client.get("/v2/home/status").json()["knowledge"]
    client.post("/v2/home/knowledge/import/" + source["id"]).raise_for_status()
    assert client.get("/v2/home/status").json()["knowledge"][0]["version"] == 2


def test_private_knowledge_isolated_from_paired_replay_and_generic_delete(owner_app):
    app, client = owner_app
    setup(client)
    device = client.post(
        "/v2/devices", json={"name": "visitor"}, headers={"Idempotency-Key": "visitor"}
    ).json()
    headers = {"Authorization": "Bearer " + device["token"]}
    info = client.post("/v2/home/knowledge", json={"title": "思路", "text": "私密参考信息"}).json()
    payload = {"text": "查我的知识库 参考信息"}
    query = client.post("/v2/turns", json=payload, headers={"Idempotency-Key": "test-key"}).json()
    assert "私密参考信息" in query["reply"]
    for url in ("turns", "sessions", "sources/" + query["evidence_id"]):
        assert client.get("/v2/" + url, headers=headers).status_code == 403
    assert client.post("/v2/turns/" + query["id"] + "/cancel", headers=headers).status_code == 403
    assert (
        client.post(
            "/v2/turns", json=payload, headers={**headers, "Idempotency-Key": "test-key"}
        ).status_code
        == 403
    )
    url = "/v2/records/" + info["id"] + "?revision=1"
    assert client.delete(url, headers=headers).status_code == 403
    assert client.delete(url).json()["detail"] == "record_kind_not_deletable"
    client.delete("/v2/home/knowledge/" + info["id"]).raise_for_status()
    with app.state.db.sessions() as s:
        for record in s.scalars(
            select(Record).where(Record.kind.in_(("home_knowledge", "round", "turn")))
        ):
            assert "私密参考信息" not in record.payload


def test_auto_limit_does_not_disappear_after_manual_requests(owner_app, monkeypatch):
    app, client = owner_app
    setup(client, autonomous=True, activities=["game"], daily_limit=1)
    home = app.state.home
    assert home.tick(NOON)["autonomous"]
    with app.state.db.tx() as s:
        for minute in range(100):
            row = app.state.db.add(
                s, "owner", "home_activity", {"activity": "game", "autonomous": False}, "completed"
            )
            row.created_at = (NOON + timedelta(minutes=minute + 1)).isoformat()
    assert home.tick(NOON + timedelta(hours=3)) is None


def test_auto_desktop_yields_on_input_but_can_request_help(owner_app, monkeypatch):
    from fairy import home

    app, client = owner_app
    setup(client, autonomous=True, activities=["douyin"], desktop_enabled=True)
    monkeypatch.setattr(home, "desktop_idle", lambda: False)
    monkeypatch.setattr(
        home, "resources", lambda *_: {"gui": True, "memory_mib": 4096, "free_mib": 1024}
    )
    monkeypatch.setattr(
        home.MacBridge,
        "status",
        lambda self: {
            "home_actions": True,
            "accessibility_permission": True,
            "execute_action_available": True,
        },
    )
    events = []

    def perform(self, kind, step, **kwargs):
        events.append(step)
        return {"verification": "foreground_verified", "application": "Safari"}

    monkeypatch.setattr(home.HomeDesktop, "perform", perform)
    assert app.state.home.tick(NOON) is None
    assert events == []
    monkeypatch.setattr(home, "desktop_idle", lambda: True)
    monkeypatch.setattr(
        home.MacBridge,
        "status",
        lambda self: {
            "home_actions": True,
            "accessibility_permission": False,
            "execute_action_available": True,
        },
    )
    result = app.state.home.tick(NOON)
    assert result["verification"] == "accessibility_permission_required" and not events


def test_stop_between_desktop_steps_prevents_further_input(owner_app, monkeypatch):
    from fairy import home

    app, client = owner_app
    setup(client, autonomous=True, activities=["douyin"], desktop_enabled=True)
    monkeypatch.setattr(home, "desktop_idle", lambda: True)
    monkeypatch.setattr(
        home, "resources", lambda *_: {"gui": True, "memory_mib": 4096, "free_mib": 1024}
    )
    monkeypatch.setattr(
        home.MacBridge,
        "status",
        lambda self: {
            "home_actions": True,
            "accessibility_permission": True,
            "execute_action_available": True,
        },
    )
    events = []

    def perform(self, kind, step, **kwargs):
        events.append(step)
        if step == "observe":
            app.state.home.stop()
        return {"verification": "foreground_verified", "application": "Safari"}

    monkeypatch.setattr(home.HomeDesktop, "perform", perform)
    assert app.state.home.tick(NOON)["status"] == "cancelled"
    assert events == ["open", "observe"]


def test_local_choice_has_no_tools_and_cannot_grant_an_application(owner_app, monkeypatch):
    from fairy import home_intent

    app, client = owner_app
    setup(client, activities=["read", "game"], autonomous=True, temperament="curious")
    client.post(
        "/v2/home/knowledge", json={"title": "私密笔记", "text": "口令不发给模型"}
    ).raise_for_status()
    app.state.home.storage.save_source("read", "choice.txt", "可选的本地读物".encode())
    requests = []

    def decide(url, payload):
        requests.append(payload)
        assert "口令" not in str(payload) and "私密" not in str(payload)
        return {"activity": "game", "wish": "我想比较两种消星棋走法。"}

    monkeypatch.setattr(home_intent, "ask_local", decide)
    with app.state.db.tx() as s:
        cfg = s.scalar(select(Record).where(Record.kind == "model_config"))
        cfg.payload = json.dumps({**json.loads(cfg.payload), "ollama_model": "test-local"})
    result = app.state.home.tick(NOON)
    assert len(requests) == 1 and result["activity"] == "game"
    assert result["wish"] == "我想比较两种消星棋走法。" and result["decided_by"] == "local_model"
    assert "tools" not in requests[0]
    monkeypatch.setattr(
        home_intent, "ask_local", lambda *_: {"activity": "desktop", "application": "WeChat"}
    )
    result = app.state.home.tick(NOON + timedelta(days=1))
    assert result["activity"] == "read" and result["decided_by"] == "interests"


def test_auto_filters_arbitrary_markup_and_unavailable_models():
    from fairy import home_intent

    assert not home_intent.valid({"activity": "game", "wish": "想去登录，请发我验证码"}, ["game"])
    assert not home_intent.valid(
        {"activity": "game", "wish": "我想在家打游戏", "command": "open"}, ["game"]
    )
    assert not home_intent.valid({"activity": "music", "wish": "我想听点音乐。"}, ["game"])
    assert home_intent.valid({"activity": "game", "wish": "想轻松玩一局消星棋。"}, ["game"])


def test_home_help_is_invalid_on_another_machine(owner_app, monkeypatch):
    from fairy import home

    app, client = owner_app
    setup(client, activities=["read"], autonomous=True)
    initiative.set_preferences(app.state.db, enabled=True)
    with app.state.db.tx() as s:
        words = "今天想要安静一点"
        ev = app.state.db.add(
            s, "owner", "evidence", {"speaker": "owner", "source_type": "user_statement", "text": words}
        )
        item = app.state.db.add(
            s,
            "owner",
            "turn",
            {
                "text": words,
                "reply": "好",
                "owner_chat": True,
                "session_id": "legacy",
                "evidence_id": ev.id,
                "source_ids": [ev.id],
            },
            "completed",
        )
        item.created_at = (NOON - timedelta(hours=1)).isoformat()
    assert app.state.home.tick(NOON)["status"] == "blocked"
    message = initiative.publish_due(app.state.db, NOON)
    assert message
    monkeypatch.setattr(home, "machine_id", lambda: "different")
    with app.state.db.sessions() as s:
        assert not initiative.deliverable(s, message, now=NOON + timedelta(minutes=1))
    assert not initiative.feed(app.state.db)


def test_home_chat_recall_motive_and_strategy(owner_app):
    app, client = owner_app
    setup(client, activities=["game"], autonomous=True)
    prior = app.state.home.tick(NOON)
    result = client.post(
        "/v2/turns", json={"text": "你为什么想在家玩游戏？"}, headers={"Idempotency-Key": "why"}
    ).json()
    assert prior["reason"] in result["reply"] and prior["lesson"] in result["reply"]
    assert len(client.get("/v2/home/status").json()["recent"]) == 1


def test_disable_while_selecting_does_not_schedule(owner_app, monkeypatch):
    from fairy import home_intent

    app, client = owner_app
    setup(client, activities=["game"], autonomous=True)

    def decide(*args):
        app.state.home.stop()
        return {"activity": "game", "wish": "我想玩一局。"}

    monkeypatch.setattr(home_intent, "prefer", decide)
    assert app.state.home.tick(NOON) is None
    assert not client.get("/v2/home/status").json()["recent"]


def test_local_choice_rejects_fictional_history_but_retains_allowed_choice():
    from fairy import home_intent

    bogus = {
        "activity": "game",
        "wish": "想用新游戏的随机地图挑战自己，毕竟最近总被队友坑，得先稳住心态！",
    }
    assert not home_intent.valid(bogus, ["game"])
    assert home_intent.checked_choice(bogus, ["game"]) == {"activity": "game", "wish": ""}
    assert not home_intent.checked_choice({**bogus, "tool": "open"}, ["game"])
    assert not home_intent.checked_choice(
        {"activity": "douyin", "wish": "我想比较两种消星棋走法。"}, ["game"]
    )
