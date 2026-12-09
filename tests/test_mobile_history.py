from uuid import uuid4

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
import pytest
from fairy.app import create_app
from tests.db import postgres_url


def test_history_preserves_legacy_turns_and_isolates_topics(tmp_path):
    app = create_app(postgres_url(tmp_path), token="test")
    c = TestClient(app, headers={"Authorization": "Bearer test"})
    service = app.state.service
    def topic(title):
        return c.post("/v2/sessions", json={"session_id": str(uuid4()), "title": title}).json()["session_id"]
    def say(text, topic_id=None, **media):
        turn = service.start_turn(text, str(uuid4()), session_id=topic_id, **media)
        return service.finish_turn(turn["id"], text="收到")

    say("旧版消息")
    work = topic("工作")
    private = topic("个人")
    say("晚餐安排", private)
    say("记录", work, media_type="audio", media_ref="voice/test.m4a", asr_text="会议纪要")
    result = c.get("/v2/sessions", params={"q": "会议", "media": "audio"}).json()
    assert [s["session_id"] for s in result] == [work]
    match = result[0]["match_id"]
    assert result[0]["message_count"] == 2
    page = c.get(f"/v2/sessions/{work}/messages", params={"around": match}).json()
    assert [m["role"] for m in page] == ["user", "assistant"]
    assert page[0]["msg_id"] == match and page[0]["asr_text"] == "会议纪要"
    path = f"/v2/sessions/{work}/messages/{match}"
    assert c.post(path + "/asr", json={"asr_text":"修订稿"}).status_code == 200
    assert c.get("/v2/sessions", params={"q": "会议"}).json() == []
    assert c.patch(path, json={"favorite": True}).json()["favorite"]
    assert c.patch(f"/v2/sessions/{work}", json={"title": "周会"}).json()["title"] == "周会"
    context, _ = service.model_context("继续", recalled=[], session_id=work)
    assert [e["user"] for e in context["entries"] if e["kind"] == "recent_dialogue"] == ["记录"]
    assert c.get("/v2/sessions/legacy/messages").json()[0]["content"] == "旧版消息"
    archive = c.get(f"/v2/sessions/{work}/export")
    assert archive.status_code == 200
    assert archive.text.startswith("周会") and "修订稿" in archive.text and "voice/test.m4a" in archive.text
    assert "晚餐安排" not in archive.text
    assert c.delete(path).status_code == 200
    assert [m["role"] for m in c.get(f"/v2/sessions/{work}/messages").json()] == ["assistant"]
    assert c.get("/v2/sessions", params={"q":"修订稿"}).json() == []
    old_client_turn = next(t for t in c.get("/v2/turns?limit=3").json() if t.get("session_id") == work)
    assert old_client_turn["text"] == "" and old_client_turn["reply"] == "收到"
    assert "media_ref" not in old_client_turn and "asr_text" not in old_client_turn


def test_upgrade_indexes_existing_turns_and_honors_later_invalidation(tmp_path):
    from sqlalchemy import create_engine, text
    from fairy.store import Base

    url = postgres_url(tmp_path)
    engine = create_engine(url)
    with engine.begin() as connection:
        Base.metadata.create_all(connection)
        connection.execute(text("CREATE TABLE schema_version(id integer primary key, version integer not null)"))
        connection.execute(text("INSERT INTO schema_version VALUES(1,2)"))
        connection.execute(text("""
            INSERT INTO records(id,scope,kind,revision,status,payload,created_at)
            VALUES ('old-turn','owner','turn',1,'completed',:body,'2026-01-01T12:00:00+00:00'),
                   ('old-evidence','owner','evidence',1,'active',:evidence,'2026-01-01T12:00:00+00:00')
        """), {"body": '{"text":"迁移前的问候","reply":"你好","source_ids":["old-evidence"]}',
               "evidence": '{"text":"迁移前的问候"}'})
    engine.dispose()

    app = create_app(url, token="test")
    c = TestClient(app, headers={"Authorization": "Bearer test"})
    page = c.get("/v2/sessions/legacy/messages").json()
    assert [row["content"] for row in page] == ["迁移前的问候", "你好"]
    assert [row["position"] for row in page] == [0, 1]
    assert c.get("/v2/sessions", params={"q":"迁移前"}).json()[0]["match_id"] == "old-turn-user"
    assert c.get("/v2/sessions/legacy/messages", params={"latest":"true", "limit":1}).json()[0]["position"] == 1
    app.state.service.invalidate("old-evidence", 1)
    assert not c.get("/v2/sessions/legacy/messages").json()
    assert not c.get("/v2/sessions", params={"q":"迁移前"}).json()
    assert "迁移前" not in c.get("/v2/sessions/legacy/export").text


def test_delete_topic_hides_history_and_blocks_stale_clients(tmp_path):
    app = create_app(postgres_url(tmp_path), token="test")
    c = TestClient(app, headers={"Authorization": "Bearer test"})
    service = app.state.service
    sid = c.post("/v2/sessions", json={"title": "删除的会话"}).json()["session_id"]
    other = c.post("/v2/sessions", json={"title": "保留的会话"}).json()["session_id"]
    turn = service.start_turn("话题中的消息", "deleted-first", session_id=sid)
    path = "/v2/sessions/" + sid
    assert c.delete(path).status_code == 200
    service.finish_turn(turn["id"], text="删除后才到达的回复")
    assert c.delete(path).status_code == 200
    assert [row["session_id"] for row in c.get("/v2/sessions").json()] == [other]
    assert c.get("/v2/sessions", params={"q": "话题中的消息"}).json() == []
    assert c.get(path + "/messages").status_code == 410
    assert c.get(path + "/export").status_code == 410
    assert c.patch(path, json={"title": "回复"}).status_code == 410
    assert c.patch(path + "/messages/" + turn["id"] + "-user", json={"favorite": True}).status_code == 410
    with pytest.raises(WebSocketDisconnect) as closed:
        with c.websocket_connect("/v2/duplex/ws") as ws:
            ws.send_json({"type": "auth", "token": "test", "routing": "local_only", "topic_id": sid})
            ws.receive_json()
    assert closed.value.code == 4404
    assert c.post("/v2/sessions", json={"session_id": sid}).status_code == 409
    assert c.post("/v2/turns", json={"session_id": sid, "text": "继续"}, headers={"Idempotency-Key": "stale"}).status_code == 410
    for url in ("/v2/turns", "/v2/turns?limit=5"):
        assert turn["id"] not in [item["id"] for item in c.get(url).json()]
    with service.db.sessions() as s:
        assert service.get(s, turn["evidence_id"], "evidence").status == "active"
    assert c.delete("/v2/sessions/" + turn["evidence_id"]).status_code == 404


def test_delete_legacy_history_starts_fresh_for_unscoped_clients(tmp_path):
    app = create_app(postgres_url(tmp_path), token="test")
    c = TestClient(app, headers={"Authorization": "Bearer test"})
    service = app.state.service
    turn = service.start_turn("旧版记录", "old-legacy")
    service.finish_turn(turn["id"], text="旧版回复")
    replay = c.post("/v2/turns", json={"session_id": "legacy", "text": "旧版记录"},
                    headers={"Idempotency-Key": "old-legacy"})
    assert replay.status_code == 200 and replay.json()["id"] == turn["id"]
    assert c.delete("/v2/sessions/legacy").status_code == 200
    assert c.get("/v2/sessions/legacy/messages").status_code == 410
    assert c.get("/v2/sessions").json() == []
    assert c.post("/v2/turns", json={"session_id": "legacy", "text": "继续"},
                  headers={"Idempotency-Key": "stale-legacy"}).status_code == 410
    assert c.post("/v2/turns", json={"text": "旧版记录"}, headers={"Idempotency-Key": "old-legacy"}).status_code == 410
    for key in ["first-new", "second-new"]:
        fresh = service.start_turn("新消息", key)
        service.finish_turn(fresh["id"], text="新回复")
    topics = c.get("/v2/sessions").json()
    assert len(topics) == 1 and topics[0]["session_id"] != "legacy"
    assert topics[0]["message_count"] == 4
    assert all("旧版" not in row["content"] for row in c.get("/v2/sessions/" + topics[0]["session_id"] + "/messages").json())
