from fastapi.testclient import TestClient

from fairy.app import create_app
from tests.db import postgres_url


def test_owner_feed_read_cursor_and_new_arrivals(tmp_path):
    app = create_app(postgres_url(tmp_path), token="test-owner")
    client = TestClient(app)
    assert client.get("/v2/notifications").status_code == 401
    client.headers["Authorization"] = "Bearer test-owner"
    with app.state.db.tx() as tx:
        app.state.db.emit(tx, "owner", "card.reminder_due", {"title": "复习"})
        app.state.db.emit(tx, "other", "card.reminder_due", {"title": "不显示"})
    first = client.get("/v2/notifications").json()
    assert first["unread"] == 1
    assert first["items"][0]["body"] == "复习"
    with app.state.db.tx() as tx:
        app.state.db.emit(tx, "owner", "worker.degraded", {"error": "backend unavailable"})
    client.post("/v2/notifications/read", json={"through": first["items"][0]["id"]}).raise_for_status()
    notices = client.get("/v2/notifications").json()
    assert notices["unread"] == 1
    assert [item["read"] for item in notices["items"]] == [False, True]
    assert notices["items"][0]["level"] == "urgent"


def test_health_and_configured_video_room(tmp_path, monkeypatch):
    client = TestClient(create_app(postgres_url(tmp_path), token="test-owner"))
    assert client.get("/v2/health").status_code == 401
    client.headers["Authorization"] = "Bearer test-owner"
    health = client.get("/v2/health").json()
    assert health["api"] == "running" and 0 <= health["disk_percent"] <= 100
    monkeypatch.setenv("FAIRY_VIDEO_ROOM_URL", "http://example.invalid/room")
    assert client.get("/v2/video/room").status_code == 503
    monkeypatch.setenv("FAIRY_VIDEO_ROOM_URL", "https://example.invalid/room")
    assert client.get("/v2/video/room").json() == {"url": "https://example.invalid/room"}


def test_private_attachment_supplies_local_model_evidence(tmp_path):
    from fairy.mobile_attachments import attachment_context
    from fairy.models import ModelRouter

    (tmp_path / "notes.txt").write_text("下周二审阅合同")
    note = attachment_context(tmp_path, "notes.txt", "file")
    context = {"entries": [], "attachment": note}
    conf = {"local_context_window": 16000, "local_max_output_tokens": 512}
    messages, _ = ModelRouter.local_messages("提取要点", context, conf)
    assert "下周二审阅合同" in messages[1]["content"]
    (tmp_path / "avatar.jpg").write_bytes(b"picture")
    context["attachment"] = attachment_context(tmp_path, "avatar.jpg", "image")
    messages, _ = ModelRouter.local_messages("描述", context, conf)
    assert messages[-1]["images"] == ["cGljdHVyZQ=="]


def test_mobile_stream_projects_reply_then_commits_one_turn(tmp_path, monkeypatch):
    import json
    import httpx

    monkeypatch.setenv("FAIRY_OLLAMA_MODEL", "local-test")
    calls = []
    def respond(req):
        payload = json.loads(req.content)
        calls.append(payload)
        assert payload["stream"] is True
        chunks = [
            {"done": False, "message": {"content": '{"reply":"你'}},
            {"done": True, "message": {"content": '好","outcome":"answered","escalation_reason":"none","memories":[]}'}},
        ]
        return httpx.Response(200, text="\n".join(json.dumps(part) for part in chunks))

    app = create_app(postgres_url(tmp_path), token="test", transport=httpx.MockTransport(respond))
    client = TestClient(app, headers={"Authorization": "Bearer test", "Idempotency-Key": "stream-1"})
    body = {"text": "hi", "routing": "local_only"}
    frames = [json.loads(line) for line in client.post("/v2/turns/stream", json=body).iter_lines()]
    assert [frame for frame in frames[:-1] if frame != {"heartbeat": True}] == [{"preview": "你"}]
    assert frames[-1]["turn"]["reply"] == "你好"
    assert len(calls) == 1
    replay = [json.loads(line) for line in client.post("/v2/turns/stream", json=body).iter_lines()]
    assert replay[-1]["turn"]["id"] == frames[-1]["turn"]["id"]
    assert len(calls) == 1
