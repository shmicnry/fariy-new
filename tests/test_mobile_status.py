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


def test_mobile_inbox_filters_before_pagination_and_keeps_global_badge(owner_app):
    app, client = owner_app
    assert client.get("/v2/capabilities").json()["mobile_inbox_actions"] is True
    with app.state.db.tx() as tx:
        for idx in range(105):
            app.state.db.emit(tx, "owner", "card.reminder_due", {"title": str(idx)})

    def page(**params):
        return client.get("/v2/notifications", params=params).raise_for_status().json()

    latest = page()["items"][0]["id"]
    client.post("/v2/notifications/read", json={"through": latest - 53}).raise_for_status()
    marked = client.post(f"/v2/notifications/{latest}/read").raise_for_status().json()
    assert marked == {"id": latest, "unread": 52}

    for read, expected in [(True, ["104"] + list(map(str, range(51, -1, -1)))),
                           (False, list(map(str, range(103, 51, -1))))]:
        first = page(read=read)
        assert len(first["items"]) == 50 and first["next"] == first["items"][-1]["id"]
        client.delete(f"/v2/notifications/{first['next']}").raise_for_status()
        second = page(read=read, before=first["next"])
        assert second["next"] is None
        assert first["unread"] == 52 and second["unread"] == (52 if read else 51)
        rows = first["items"] + second["items"]
        assert all(row["read"] == read for row in rows)
        assert [row["body"] for row in rows] == expected


def test_single_read_and_delete_preserve_source_and_do_not_advance_legacy_cursor(owner_app):
    from fairy.store import Event, Record

    app, client = owner_app
    with app.state.db.tx() as tx:
        source = app.state.db.add(tx, "owner", "card", {"title": "保留"})
        for title in ("第一条", "第二条", "第三条"):
            app.state.db.emit(tx, "owner", "card.reminder_due", {"title": title, "id": source.id})
    current = client.get("/v2/notifications").json()["items"]
    newest, middle, oldest = [row["id"] for row in current]
    for _ in range(2):
        assert client.post(f"/api/v1/notifications/{middle}/read").json() == {"id": middle, "unread": 2}
    assert [r["read"] for r in client.get("/v2/notifications").json()["items"]] == [False, True, False]
    for seq, count in [(middle, 2), (newest, 1)]:
        for _ in range(2):
            assert client.delete(f"/api/v1/notifications/{seq}").json() == {"id": seq, "unread": count}
        assert client.post(f"/v2/notifications/{seq}/read").status_code == 404
    with app.state.db.tx() as tx:
        assert tx.get(Event, middle).type == "card.reminder_due"
        assert tx.get(Record, source.id).status == "active"
        app.state.db.emit(tx, "owner", "approval.proposed", {"title": "新到"})
    client.post("/v2/notifications/read", json={"through": newest}).raise_for_status()
    page = client.get("/v2/notifications").json()
    assert page["unread"] == 1
    assert [(r["body"], r["read"]) for r in page["items"]] == [("新到", False), ("第一条", True)]
    assert client.delete(f"/v2/notifications/{oldest}").json()["unread"] == 1
    assert client.get("/v2/notifications?read=true").json() == {"items": [], "unread": 1, "next": None}


def test_inbox_rejects_non_owner_and_unrelated_events(owner_app):
    from fairy.store import Event

    app, client = owner_app
    paired = client.post("/v2/devices", json={"name": "test"}, headers={"Idempotency-Key": "pair"}).json()
    with app.state.db.tx() as tx:
        app.state.db.emit(tx, "other", "card.reminder_due", {})
        app.state.db.emit(tx, "owner", "unrelated", {})
        ids = [event.seq for event in tx.query(Event).all()]
    for seq in ids + [max(ids) + 1]:
        assert client.post(f"/v2/notifications/{seq}/read").status_code == 404
        assert client.delete(f"/v2/notifications/{seq}").status_code == 404
    for prefix in ["/v2", "/api/v1"]:
        for auth, status in [("", 401), ("Bearer " + paired["token"], 403)]:
            for method, suffix in [("GET", ""), ("POST", "/read"), ("POST", "/1/read"), ("DELETE", "/1")]:
                result = client.request(method, prefix + "/notifications" + suffix, headers={"Authorization": auth})
                assert result.status_code == status, result.text


def test_concurrent_delete_cannot_be_undone_by_read(owner_app):
    from concurrent.futures import ThreadPoolExecutor

    app, client = owner_app
    with app.state.db.tx() as tx:
        app.state.db.emit(tx, "owner", "worker.degraded", {"error": "test"})
    seq = client.get("/v2/notifications").json()["items"][0]["id"]
    path = f"/v2/notifications/{seq}"
    with ThreadPoolExecutor(max_workers=3) as pool:
        read = pool.submit(client.post, path + "/read")
        delete = pool.submit(client.delete, path)
        replay = pool.submit(client.delete, path)
    assert read.result().status_code in (200, 404)
    assert delete.result().json() == replay.result().json() == {"id": seq, "unread": 0}
    assert client.get("/v2/notifications").json() == {"items": [], "unread": 0, "next": None}
