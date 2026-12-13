import asyncio
import hashlib
import json

import httpx
import pytest
from fastapi import HTTPException, Request

from fairy import mobile_stream
from fairy.app import TurnInput, create_app
from fairy.models import Result
from tests.db import postgres_url


def stream_app(tmp_path, monkeypatch, answer):
    app = create_app(postgres_url(tmp_path), token="test")
    monkeypatch.setattr(app.state.router, "answer", answer)
    api = next(route.app for route in app.routes if route.path == "/v2")
    stream = next(route.endpoint for route in api.routes if getattr(route, "path", None) == "/turns/stream")
    return app, stream


async def open_stream(stream, key="k", text="请描述今天"):
    request = Request({"type": "http", "headers": []})
    response = await stream(TurnInput(text=text, routing="local_only"), request=request, k=key,
                            principal={"principal": "owner", "device_id": None})
    return response.body_iterator


def test_refresh_while_thinking_does_not_duplicate_a_sent_message(tmp_path, monkeypatch):
    async def scenario():
        started, resume = asyncio.Event(), asyncio.Event()

        async def answer(*args, preview):
            started.set()
            await resume.wait()
            return Result(reply="先按主题分。")

        app, _ = stream_app(tmp_path, monkeypatch, answer)
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://testserver",
            headers={"Authorization": "Bearer test"},
        ) as c:
            text = "我明天准备整理个人知识库，具体怎么做还没想好"
            key = "Ac9435be-1ac6-4039-931d-36DF7dCC1212"
            body = {"text": text, "routing": "local_only", "session_id": "legacy"}
            endpoint = "/v2/turns/stream"
            current = {"X-Fairy-Request-Echo": "sha256"}
            history = "/v2/conversation/messages"
            req = asyncio.create_task(c.post(endpoint, json=body, headers={"Idempotency-Key": key}))
            try:
                await asyncio.wait_for(started.wait(), 3)
                legacy = (await c.get(history)).raise_for_status()
                echoed = (await c.get(history, headers=current)).raise_for_status()
                for page in (legacy, echoed):
                    assert page.headers.get("cache-control") == "private, no-store"
                    assert "x-fairy-request-echo" in page.headers.get("vary", "").lower()
                assert legacy.json()["messages"] == []
                pending, = echoed.json()["messages"]
                assert pending["turn_status"] == "pending"
                assert pending["client_request_hash"] == hashlib.sha256(key.encode()).hexdigest()
                topic, = (await c.get("/v2/sessions/legacy/messages")).raise_for_status().json()
                assert topic == pending
            finally:
                resume.set()
                result = await req
            assert json.loads(result.text.splitlines()[-1])["turn"]["id"] == pending["turn_id"]
            for new_key in (key, key.lower()):
                (await c.post(endpoint, json=body, headers={"Idempotency-Key": new_key})).raise_for_status()
            rows = (await c.get("/api/v1/conversation/messages")).raise_for_status().json()["messages"]
            assert len(rows) == 4 and all(x["turn_status"] == "completed" for x in rows)
            assert [x["client_request_hash"] for x in rows if x["role"] == "user"] == [
                hashlib.sha256(k.encode()).hexdigest() for k in (key, key.lower())]
            assert not any(x.get("client_request_hash") for x in rows if x["role"] == "assistant")
            assert key not in json.dumps(rows)

    asyncio.run(scenario())


def test_disconnected_stream_commits_and_replays_once(tmp_path, monkeypatch):
    async def scenario():
        started, resumed, generated = asyncio.Event(), asyncio.Event(), asyncio.Event()
        calls = []

        async def answer(*args, preview):
            calls.append(True)
            await preview("你好")
            started.set()
            await resumed.wait()
            generated.set()
            return Result(reply="你好，世界")

        app, _ = stream_app(tmp_path, monkeypatch, answer)
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://testserver",
            headers={"Authorization": "Bearer test", "Idempotency-Key": "same"},
        ) as client:
            body = {"text": "请描述今天", "routing": "local_only"}
            path = "/v2/turns/stream"
            request = asyncio.create_task(client.post(path, json=body))
            await asyncio.wait_for(started.wait(), 1)
            request.cancel()
            with pytest.raises(asyncio.CancelledError):
                await request

            pending = await client.post(path, json=body)
            pending_turn = json.loads(pending.text.splitlines()[-1])["turn"]
            assert pending_turn["status"] == "pending"
            resumed.set()
            await asyncio.wait_for(generated.wait(), 1)
            replay = await client.post(path, json=body)
            assert "content-encoding" not in replay.headers
            assert replay.headers["content-type"].startswith("application/x-ndjson")
            turn = json.loads(replay.text.splitlines()[-1])["turn"]
            assert turn["id"] == pending_turn["id"]
            assert turn["status"] == "completed" and turn["reply"] == "你好，世界"
            assert len(app.state.service.list("turn")) == len(calls) == 1

    asyncio.run(scenario())


def test_slow_reader_does_not_stall_generation(tmp_path, monkeypatch):
    async def scenario():
        generated = asyncio.Event()

        async def answer(*args, preview):
            for size in range(1, 50):
                await preview("字" * size)
            generated.set()
            return Result(reply="完整回复")

        app, stream = stream_app(tmp_path, monkeypatch, answer)
        async with app.router.lifespan_context(app):
            reader = await open_stream(stream)
            await anext(reader)
            try:
                await asyncio.wait_for(generated.wait(), 1)
                frames = [json.loads(line) async for line in reader]
                assert frames[-1]["turn"]["reply"] == "完整回复"
                assert len(frames) <= 3
            finally:
                await reader.aclose()

    asyncio.run(scenario())


def test_silent_model_gets_heartbeats_and_shutdown_persists_failure(tmp_path, monkeypatch):
    async def scenario():
        started = asyncio.Event()

        async def answer(*args, preview):
            started.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(mobile_stream, "HEARTBEAT_SECONDS", 0.02, raising=False)
        app, stream = stream_app(tmp_path, monkeypatch, answer)
        async with app.router.lifespan_context(app):
            reader = await open_stream(stream)
            for _ in range(2):
                frame = await asyncio.wait_for(anext(reader), 1)
                assert json.loads(frame) == {"heartbeat": True}
            await started.wait()
            await reader.aclose()
        turn, = app.state.service.list("turn")
        assert turn["status"] == "failed" and turn["error"] == "request_cancelled"

    asyncio.run(scenario())


def test_full_capacity_and_deadline_release_generation_slot(tmp_path, monkeypatch):
    async def scenario():
        started = asyncio.Event()

        async def answer(*args, preview):
            started.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(mobile_stream, "MAX_STREAM_JOBS", 1)
        monkeypatch.setattr(mobile_stream, "TURN_DEADLINE_SECONDS", 0.3)
        app, stream = stream_app(tmp_path, monkeypatch, answer)
        async with app.router.lifespan_context(app):
            reader = await open_stream(stream)
            await asyncio.wait_for(started.wait(), 1)
            with pytest.raises(HTTPException) as exc:
                await open_stream(stream, key="busy")
            assert exc.value.status_code == 503
            frames = [json.loads(line) async for line in reader]
            assert frames[-1] == {"status": 504, "error": "turn_timed_out"}
            turn, = app.state.service.list("turn")
            assert turn["status"] == "failed"
            replay = [json.loads(line) async for line in await open_stream(stream)]
            assert replay[-1]["turn"]["id"] == turn["id"]

    asyncio.run(scenario())
