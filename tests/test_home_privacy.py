"""Home inputs and home event payloads are private to the owner."""

import asyncio
import json

import pytest


@pytest.fixture
def paired(owner_app):
    app, client = owner_app
    device = (
        client.post("/v2/devices", json={"name": "测试设备"}, headers={"Idempotency-Key": "pair"})
        .raise_for_status()
        .json()
    )
    return app, client, {"Authorization": "Bearer " + device["token"]}


def test_device_cannot_bypass_home_mac_authorization_through_skills(paired):
    _, client, device = paired
    for route in ("config", "mac/status", "mac/apps", "mac/files?path=/tmp", "skills/registry",
                  "home/wechat/status", "home/media", "home/matches"):
        assert client.get("/v2/" + route, headers=device).status_code == 403, route
    for command in ("install", "grant", "disable", "invoke"):
        response = client.post("/v2/skills/registry/test/" + command, headers=device, json={})
        assert response.status_code == 403, command


def test_device_snapshot_omits_pending_input_and_its_attention_links(paired):
    app, client, device = paired
    service = app.state.service
    material = service.material("公开课程", "测试课程原文", "course")["material"]
    with app.state.db.tx() as s:
        goal = app.state.db.add(s, "owner", "goal", {"title": "练习", "source_ids": [material["id"]]})
    turn = service.start_turn("使用学到的技能 私人换算 123 箱", "pending", owner_chat=True)
    owner = client.get("/v2/cognition/snapshot").raise_for_status().json()
    assert owner["pending_turns"][0]["text"] == turn["text"]
    assert owner["attention"]["focus"]["node_id"] == turn["id"]

    snapshot = client.get("/v2/cognition/snapshot", headers=device).raise_for_status().json()
    assert snapshot["pending_turns"] == []
    body = json.dumps(snapshot, ensure_ascii=False)
    assert all(value not in body for value in (turn["text"], turn["id"], turn["evidence_id"]))
    assert snapshot["attention"]["focus"]["node_id"] == goal.id
    assert [source["id"] for source in snapshot["sources"]] == [material["id"]]


def test_device_event_filter_is_applied_before_limit_and_head(paired):
    app, client, device = paired
    after = client.get("/v2/events/head", headers=device).json()["seq"]
    with app.state.db.tx() as s:
        app.state.db.emit(s, "owner", "home.grant_changed", {"id": "private-source", "target": "work"})
        app.state.db.emit(s, "owner", "card.created", {"id": "visible"})
        app.state.db.emit(s, "owner", "home.task_changed", {"id": "private-task", "code": "blocked"})
    endpoint = f"/v2/events?after={after}"
    owner = client.get(endpoint).raise_for_status().json()
    assert [event["type"] for event in owner] == [
        "home.grant_changed",
        "card.created",
        "home.task_changed",
    ]
    assert client.get("/v2/events/head").json()["seq"] == owner[-1]["seq"]
    assert client.get(endpoint + "&limit=1", headers=device).json() == [owner[1]]
    assert client.get(endpoint, headers=device).json() == [owner[1]]
    assert client.get("/v2/events/head", headers=device).json()["seq"] == owner[1]["seq"]


def test_device_live_stream_skips_private_events(paired):
    app, client, device = paired
    after = client.get("/v2/events/head").json()["seq"]
    with app.state.db.tx() as s:
        app.state.db.emit(s, "owner", "home.learned", {"id": "private-lesson"})
        app.state.db.emit(s, "owner", "card.created", {"id": "visible"})

    async def read_stream():
        # TestClient buffers an infinite stream. Disconnect after the expected public event.
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/v2/stream",
            "query_string": f"after={after}".encode(),
            "headers": [(b"host", b"testserver"), (b"authorization", device["Authorization"].encode())],
        }
        done = asyncio.Event()
        chunks = []

        async def receive():
            await done.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            chunk = message.get("body", b"")
            chunks.append(chunk)
            if b"event: card.created" in chunk:
                done.set()

        await asyncio.wait_for(app(scope, receive, send), 5)
        return b"".join(chunks)

    body = asyncio.run(read_stream())
    assert b"visible" in body
    assert b"private-lesson" not in body and b"event: home." not in body
