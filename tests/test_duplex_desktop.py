"""Real duplex transports with synthetic audio, no microphone, camera or Mac actions."""
import asyncio
import base64
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

import fairy
from fairy.duplex import DuplexSession, wav_wrap
from tests.test_duplex import LOUD, SILENT, auth, drain, factory, fake_voice, frame, is_state

WORDS = "我来接管 Mac。"
REPLY = "已暂停后续桌面操作。"
PCM = LOUD * 32 + SILENT * 35


@pytest.fixture
def intervene(monkeypatch):
    check = Mock(return_value=REPLY)
    monkeypatch.setattr(fairy, "desktop_voice", SimpleNamespace(intervene=check), raising=False)
    return check


def test_web_barge_in_stops_speech_and_bypasses_pending_chat_and_camera(factory, intervene):
    app, client = factory()
    fake_voice(app, WORDS)
    with client, client.websocket_connect("/v2/duplex/ws") as ws:
        ws.send_json({"type": "auth", "token": "test", "topic_id": "legacy", "routing": "local_only"})
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "text", "text": "你好"})
        prior, _ = drain(ws, lambda m: m["type"] == "speech")
        app.state.service.start_turn("慢回复", "busy", owner_chat=True)
        ws.send_json({"type": "camera_mode", "enabled": True})
        ws.send_bytes(PCM)
        stopped, _ = drain(ws, lambda m: m["type"] == "stop_playback")
        assert stopped["item_id"] == prior["item_id"]
        answer, events = drain(ws, lambda m: m["type"] in ("speech", "request_frame", "error"))
        assert answer["type"] == "speech" and answer["text"] == REPLY
        assert any(m["type"] == "reply" and m["text"] == REPLY for m in events)
        assert all(m["type"] != "transcript" for m in events)
        intervene.assert_called_once_with(app.state.db, WORDS, "legacy")
        assert WORDS not in client.get("/v2/turns").text
        ws.send_json({"type": "playback_ack", "item_id": answer["item_id"],
                      "playback_id": answer["playback_id"], "played": True, "seq": 0})
        drain(ws, is_state("idle"))
        ws.send_bytes(PCM)
        _, events = drain(ws, lambda m: is_state("idle")(m) or m["type"] in ("request_frame", "speech"))
        assert not any(m["type"] in ("request_frame", "speech") for m in events)
        assert intervene.call_count == 1


@pytest.mark.parametrize("mode", ["voice", "video"])
def test_iphone_reordered_audio_replies_once_without_transcript_or_model(factory, intervene, mode):
    app, client = factory()
    fake_voice(app, WORDS)
    spoken = []
    app.state.voice.speak = lambda text: spoken.append(text) or wav_wrap(LOUD * 4)
    with client:
        route = "/v2/duplex/mobile"
        result = client.post(route, json={"session_id": "legacy", "call_mode": mode}).raise_for_status()
        call = route + "/" + result.json()["session_id"]
        if mode == "video":
            client.post(call + "/control", json={"type": "camera_mode", "enabled": True}).raise_for_status()
        for n in (1, 1, 0, 0):
            body = {"sequence": n, "pcm": base64.b64encode(SILENT * 35 if n else LOUD * 32).decode()}
            client.post(call + "/audio", json=body).raise_for_status()
        cursor = 0
        seen = []
        for _ in range(10):
            response = client.get(call + "/events", params={"after": cursor}).raise_for_status().json()
            cursor = response["cursor"]
            seen.extend(response["events"])
            if any(e["type"] in ("speech", "request_frame", "error") for e in seen):
                break
        assert spoken == [REPLY]
        assert not any(e["type"] in ("transcript", "reply", "request_frame") for e in seen)
        speech, = [e for e in seen if e["type"] == "speech"]
        assert not speech["text"] and speech["audio_parts"] > 0
        intervene.assert_called_once_with(app.state.db, WORDS, "legacy")
        assert client.get("/v2/turns").json() == []
        client.delete(call).raise_for_status()


def session(transcript, owner=True):
    runtime = SimpleNamespace(
        db=object(), sessions=set(), turn_gate=asyncio.Lock(),
        run_turn=AsyncMock(return_value={"id": "normal", "reply": "普通回答"}),
        voice=SimpleNamespace(transcribe=Mock(return_value=transcript), speak=lambda _: b"audio"),
    )
    dx = DuplexSession(None, runtime, "web-id", {"owner_chat": owner, "session_id": "my-topic"})
    dx.events = []

    async def deliver(event):
        dx.events.append(event)
        if event["type"] == "speech":
            dx.ack(event["item_id"], event["seq"], True, event["playback_id"])

    dx.send = deliver
    return dx


async def settle(dx):
    while dx.turn_task and not dx.turn_task.done():
        await asyncio.wait_for(dx.turn_task, timeout=2)


def test_no_wait_for_model_gate_or_followup_and_no_fallback_on_failure(intervene):
    async def check():
        dx = session({"text": WORDS})
        dx.heard_call_followup = "pending"
        async with dx.runtime.turn_gate:
            await dx.handle_audio(PCM)
            await settle(dx)
        intervene.assert_called_once_with(dx.runtime.db, WORDS, "my-topic")
        assert dx.heard_call_followup == "pending"
        assert dx.state == "idle"
        assert any(event.get("text") == REPLY for event in dx.events)
        dx.runtime.run_turn.assert_not_awaited()

        intervene.side_effect = RuntimeError("private details")
        dx = session({"text": WORDS})
        await dx.handle_audio(PCM)
        await settle(dx)
        dx.runtime.run_turn.assert_not_awaited()
        assert dx.state == "idle" and "private details" not in str(dx.events)
        assert any(e["type"] == "error" and e["detail"] == "desktop_control_unavailable" for e in dx.events)

    asyncio.run(check())


def test_device_text_partial_cloud_and_backchannels_cannot_intervene(intervene):
    async def check():
        dx = session({"text": WORDS}, owner=False)
        await dx.handle_audio(PCM)
        await settle(dx)
        dx = session({"text": WORDS})
        await dx.handle_json({"type": "text", "text": WORDS, "channel": "audio"})
        await settle(dx)
        await dx.handle_audio(LOUD * 5 + SILENT * 32)
        assert not dx.runtime.voice.transcribe.called
        for flag in ({"final": False}, {"is_final": False}, {"partial": True},
                     {"cloud_used": True}, {"provider": "cloud"}):
            dx = session({"text": WORDS, **flag})
            await dx.handle_audio(PCM)
            await settle(dx)
        intervene.assert_not_called()

    asyncio.run(check())


def test_forced_cut_at_speech_limit_and_its_tail_are_not_control_sentences(intervene):
    async def check():
        dx = session({"text": WORDS})
        for _ in range(15):
            await dx.handle_audio(LOUD * 100)
        await settle(dx)
        await dx.handle_audio(PCM)
        await settle(dx)
        intervene.assert_not_called()
        await dx.handle_audio(PCM)
        await settle(dx)
        intervene.assert_called_once_with(dx.runtime.db, WORDS, "my-topic")

    asyncio.run(check())


@pytest.mark.parametrize("kind", ["text", "delegate"])
@pytest.mark.parametrize("words", [WORDS, "在家刷抖音。"])
def test_duplex_text_and_delegation_cannot_route_around_voice_gate(factory, intervene, monkeypatch, kind, words):
    app, client = factory()
    fake_voice(app)
    launch = Mock(return_value={"summary": "no real launch"})
    monkeypatch.setattr(app.state.home, "run", launch)
    with client, client.websocket_connect("/v2/duplex/ws") as ws:
        auth(ws)
        ws.send_json({"type": kind, "text": words, "channel": "audio"})
        drain(ws, lambda e: e["type"] == "speech")
        assert not client.get("/v2/home/desktop").raise_for_status().json()["paused"]
    launch.assert_not_called()
    intervene.assert_not_called()


def test_packet_boundary_does_not_blend_the_next_utterance_into_a_command(intervene):
    async def check():
        dx = session({"text": WORDS})
        combined = LOUD * 32 + SILENT * 30 + LOUD * 12
        await dx.handle_audio(combined[:347])
        await dx.handle_audio(combined[347:])
        await settle(dx)
        recorded = dx.runtime.voice.transcribe.call_args.args[0].audio_base64
        assert base64.b64decode(recorded) == wav_wrap(LOUD * 32 + SILENT * 30)
        intervene.assert_called_once()

    asyncio.run(check())


def test_late_transcript_after_close_cannot_take_over(intervene):
    async def check():
        dx = session({"text": WORDS})
        began = threading.Event()
        release = threading.Event()

        def delayed(_body):
            began.set()
            release.wait(2)
            return {"text": WORDS}

        dx.runtime.voice.transcribe.side_effect = delayed
        await dx.handle_audio(PCM)
        assert await asyncio.to_thread(began.wait, 2)
        dx.close()
        release.set()
        await asyncio.gather(dx.turn_task, return_exceptions=True)
        intervene.assert_not_called()
        dx.runtime.run_turn.assert_not_awaited()

    asyncio.run(check())


def test_call_can_pause_during_a_pending_turn_but_voice_cannot_release(factory):
    app, client = factory()
    inputs = iter((WORDS, "解除 Mac 接管", "Mac 操作进度"))
    app.state.voice.transcribe = lambda _: {
        "text": next(inputs), "provider": "local_whisper", "cloud_used": False,
    }
    app.state.voice.speak = lambda text: b"RIFFfake"
    with client, client.websocket_connect("/v2/duplex/ws") as ws:
        auth(ws)
        app.state.service.start_turn("已在处理", "busy", owner_chat=True)
        for i, phrase in enumerate(("已接管", "文字", "已接管")):
            ws.send_bytes(frame(3200 + i) * 32 + SILENT * 30)
            result, events = drain(ws, lambda e: e["type"] in ("reply", "error"))
            assert phrase in result["text"] and not result["route"]["cloud_used"]
            assert not any(e["type"] == "transcript" for e in events)
            assert client.get("/v2/home/desktop").raise_for_status().json()["paused"]
            while True:
                part, _ = drain(ws, lambda e: e["type"] == "speech")
                ws.send_json({"type": "playback_ack", "item_id": part["item_id"], "seq": part["seq"],
                              "played": True, "playback_id": part["playback_id"]})
                if part["final"]:
                    break
            drain(ws, is_state("idle"))
        assert len(client.get("/v2/turns").raise_for_status().json()) == 1
