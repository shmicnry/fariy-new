"""Full-duplex voice: VAD, WebSocket protocol, barge-in vs backchannel,
background work delivery lifecycle, restart recovery, and contrast-based
evolution composition (ideas absorbed from Realtime-Venus / Harness2)."""
import asyncio
import base64
import json
import struct
import time
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from fairy.app import create_app
from fairy import initiative
from fairy.duplex import EnergyVad, split_sentences, wav_wrap
from tests.db import postgres_url
from tests.test_p1 import local, post, saved_memory


def frame(amp: int) -> bytes:
    return struct.pack("<h", amp) * 320  # one 20ms PCM16LE mono frame @16kHz


LOUD = frame(3000)
SILENT = frame(0)


@pytest.fixture
def factory(tmp_path, monkeypatch):
    monkeypatch.setenv("FAIRY_OLLAMA_MODEL", "fixture")
    url = postgres_url(tmp_path)  # one schema per test; restart test shares it

    def make(handler=None):
        app = create_app(
            url,
            token="test",
            transport=httpx.MockTransport(handler or (lambda req: local())),
        )
        c = TestClient(app)
        c.headers["Authorization"] = "Bearer test"
        return app, c

    return make


def fake_voice(app, transcript="我喜欢温水"):
    app.state.voice.speak = lambda text: b"RIFFfake"
    app.state.voice.transcribe = lambda body: {"text": transcript}


def auth(ws):
    ws.send_json({"type": "auth", "token": "test"})
    ready = ws.receive_json()
    assert ready["type"] == "ready"
    return ready


def test_mobile_voice_call_uses_server_audio_without_creating_chat_messages(factory):
    app, c = factory()
    fake_voice(app, transcript="这是通话里的问题")
    app.state.voice.speak = lambda text: wav_wrap(LOUD)
    with c, c.websocket_connect("/v2/duplex/ws") as ws:
        ws.send_json({"type": "auth", "token": "test", "topic_id": "legacy",
                      "routing": "local_only", "mobile_call": True})
        ready = ws.receive_json()
        assert ready["type"] == "ready" and ready["mobile_call"]
        ws.send_bytes(LOUD * 32)
        ws.send_bytes(SILENT * 35)
        speech, seen = drain(ws, lambda m: m.get("type") == "speech")
        assert speech["audio_base64"]
        assert not any(m.get("type") in {"transcript", "reply"} for m in seen)
        assert c.get("/v2/conversation/messages").json()["messages"] == []
        assert c.get("/v2/turns").json() == []


@pytest.mark.parametrize(("transcript", "expected"), [
    ("Fairy，你听得见我吗？", "听得见"),
    ("你聽得見我說話嗎？", "听得见"),
    ("我喜欢喝什么？", "温水"),
])
def test_mobile_call_answers_connection_check_and_confirmed_memory_without_generation(factory, transcript, expected):
    model_requests, spoken = [], []

    def model(request):
        if request.url.path == "/api/chat":
            model_requests.append(request)
        return local("模型回答。")

    app, c = factory(model)
    fake_voice(app, transcript=transcript)

    def speak(text):
        spoken.append(text)
        return wav_wrap(LOUD)

    app.state.voice.speak = speak
    with c:
        saved_memory(c, "我喜欢喝温水。")
        with c.websocket_connect("/v2/duplex/ws") as ws:
            ws.send_json({"type": "auth", "token": "test", "topic_id": "legacy",
                          "routing": "local_only", "mobile_call": True})
            assert ws.receive_json()["mobile_call"]
            ws.send_bytes(LOUD * 32)
            ws.send_bytes(SILENT * 35)
            drain(ws, lambda m: m["type"] == "speech")
    assert any(expected in text for text in spoken)
    assert model_requests == []


@pytest.mark.parametrize(("transcript", "voice_unavailable", "models"), [
    ("这周过得有点快。", False, ["voice-fixture"]),
    ("这周过得有点快。", True, ["voice-fixture", "fixture"]),
    ("请详细推导等差数列的求和公式。", False, ["fixture"]),
])
def test_mobile_call_model_selection(factory, monkeypatch, transcript, voice_unavailable, models):
    monkeypatch.setenv("FAIRY_CALL_MODEL", "voice-fixture")
    payloads = []

    def model(request):
        payload = json.loads(request.content)
        payloads.append(payload)
        if voice_unavailable and payload["model"] == "voice-fixture":
            return httpx.Response(404)
        return local("这是一条简短的语音回复。")

    app, c = factory(model)
    fake_voice(app, transcript=transcript)
    app.state.voice.speak = lambda text: wav_wrap(LOUD)
    with c, c.websocket_connect("/v2/duplex/ws") as ws:
        ws.send_json({"type": "auth", "token": "test", "topic_id": "legacy",
                      "routing": "local_only", "mobile_call": True})
        assert ws.receive_json()["mobile_call"]
        ws.send_bytes(LOUD * 32)
        ws.send_bytes(SILENT * 35)
        drain(ws, lambda m: m["type"] == "speech")
    assert [payload["model"] for payload in payloads] == models
    assert all(payload["think"] is False for payload in payloads)


def test_short_noise_does_not_cancel_a_reply_that_is_thinking(factory):
    app, c = factory()
    fake_voice(app)

    async def answer(*args, **kwargs):
        await asyncio.sleep(0.15)
        return {"id": "test-voice", "reply": "四十二。"}

    app.state.duplex.run_turn = answer
    with c, c.websocket_connect("/v2/duplex/ws") as ws:
        auth(ws)
        ws.send_json({"type": "text", "text": "请回答四十二。"})
        drain(ws, is_state("thinking"))
        ws.send_bytes(LOUD * 5)
        ws.send_bytes(SILENT * 35)
        first, _ = drain(ws, lambda m: m["type"] == "speech" or is_state("idle")(m))
        assert first["type"] == "speech"


def test_silent_mobile_call_follows_up_on_an_experience_and_remembers_the_answer(factory, monkeypatch):
    monkeypatch.setattr("fairy.duplex.CALL_FOLLOWUP_IDLE_SECONDS", .01, raising=False)
    spoken = []
    requests = []

    def model(request):
        if request.url.path == "/api/chat":
            requests.append(json.loads(request.content))
        return local("听起来练习已经有进展了。")

    app, c = factory(model)
    service = app.state.service
    original = service.start_turn("我准备练钢琴和弦，下次再聊练习进度", "call-story", owner_chat=True)
    service.finish_turn(original["id"], text="好，回头聊。")

    def speak(text):
        spoken.append(text)
        return wav_wrap(LOUD * 4)

    fake_voice(app, transcript="钢琴和弦已经练会了。")
    app.state.voice.speak = speak
    with c:
        mobile = "/v2/duplex/mobile"
        session = c.post(mobile, json={"session_id": "legacy"}).json()
        call = mobile + "/" + session["session_id"]
        assert c.post(call + "/audio", json={"sequence": 0, "pcm": base64.b64encode(SILENT * 20).decode()}).is_success
        cursor = 0
        for _ in range(3):
            page = c.get(call + "/events", params={"after": cursor}).json()
            cursor = page["cursor"]
            speech = next((event for event in page["events"] if event["type"] == "speech"), None)
            if speech:
                break
        assert speech and speech["kind"] == "initiative" and speech["audio_parts"] > 0
        assert not requests and spoken[0] == "你之前提过要练钢琴和弦，后来有进展吗？"
        ack = {"type": "playback_ack", "item_id": speech["item_id"], "playback_id": speech["playback_id"],
               "seq": speech["seq"], "played": True}
        assert c.post(call + "/control", json=ack).is_success

        pcm = base64.b64encode(LOUD * 18 + SILENT * 36).decode()
        assert c.post(call + "/audio", json={"sequence": 1, "pcm": pcm}).is_success
        for _ in range(9):
            page = c.get(call + "/events", params={"after": cursor}).json()
            cursor = page["cursor"]
            if any(event["type"] == "speech" and event["kind"] == "reply" for event in page["events"]):
                break
        experience, = service.list("call_followup")
        assert experience["status"] == "answered" and original["id"] in experience["source_ids"]
        assert experience["answer_turn_id"] in experience["source_ids"]
        assert "call_followup" in requests[-1]["messages"][1]["content"]
        assert [turn["id"] for turn in c.get("/v2/turns").json()] == [original["id"]]
        assert c.delete(call).is_success
    later = datetime.now(timezone.utc) + timedelta(minutes=11)
    assert initiative.reflect_idle(app.state.db, later) == 1
    with app.state.db.sessions() as session:
        learned, = initiative.relevant_reflections(session, "legacy", "钢琴和弦", now=later)
    assert "已经练会了" in learned["observation"]
    assert original["id"] in learned["source_revisions"]
    assert not initiative.reserve_call_followup(app.state.db, "legacy", now=later)


def test_call_followup_respects_reflection_setting_and_private_sources(factory):
    app, _ = factory()
    service = app.state.service
    source = service.start_turn("我还没决定要不要聊工资", "private-call-story", owner_chat=True)
    service.finish_turn(source["id"], text="知道了。")
    assert initiative.reserve_call_followup(app.state.db, "legacy") is None
    source = service.start_turn("我准备练钢琴和弦", "visible-call-story", owner_chat=True)
    service.finish_turn(source["id"], text="知道了。")
    initiative.set_preferences(app.state.db, reflection_enabled=False)
    assert initiative.reserve_call_followup(app.state.db, "legacy") is None


def test_unplayed_call_question_can_be_reconsidered_but_revoked_source_cannot(factory):
    app, _ = factory()
    service, db = app.state.service, app.state.db
    source = service.start_turn("我昨天去了音乐会", "revocable-call-story", owner_chat=True)
    service.finish_turn(source["id"], text="回头聊。")
    first = initiative.reserve_call_followup(db, "legacy")
    assert first and initiative.call_followup_playable(db, first["id"])
    assert not initiative.reserve_call_followup(db, "legacy")
    assert not initiative.finish_call_followup(db, first["id"], played=False)
    second = initiative.reserve_call_followup(db, "legacy")
    assert second and second["id"] != first["id"]
    with db.tx() as session:
        initiative.revoke_derived(db, session, [source["id"]])
    assert not initiative.call_followup_playable(db, second["id"])
    assert not initiative.finish_call_followup(db, second["id"], played=True)


def test_unrelated_response_is_not_learned_as_progress_on_a_call_followup(factory):
    app, _ = factory()
    service, db = app.state.service, app.state.db
    source = service.start_turn("我准备练钢琴和弦", "followup-piano", owner_chat=True)
    service.finish_turn(source["id"], text="想起来再聊。")
    followup = initiative.reserve_call_followup(db, "legacy")
    assert initiative.finish_call_followup(db, followup["id"], played=True)
    answer = service.start_turn("我已经吃完饭了", "unrelated-call-answer", owner_chat=True, call_only=True)
    service.finish_turn(answer["id"], text="吃过了呀。")
    initiative.record_call_followup_answer(db, followup["id"], answer["id"])
    attempt, = service.list("call_followup")
    assert attempt["status"] == "heard" and "answer_turn_id" not in attempt


@pytest.mark.parametrize(("question", "expected"), [
    ("現在幾點了？", "点"),
    ("你現在在哪裡？", "测试市"),
])
def test_call_time_and_host_location_use_tools_without_camera_or_model(factory, monkeypatch, question, expected):
    monkeypatch.setenv("FAIRY_HOST_CITY", "测试市")
    app, c = factory(lambda request: pytest.fail("Call facts should skip model generation"))
    spoken = []

    def speak(text):
        spoken.append(text)
        return wav_wrap(LOUD)

    app.state.voice.speak = speak
    with c, c.websocket_connect("/v2/duplex/ws") as ws:
        ws.send_json({"type": "auth", "token": "test", "topic_id": "legacy", "routing": "local_only",
                      "mobile_call": True, "timezone": "Asia/Shanghai"})
        assert ws.receive_json()["mobile_call"]
        ws.send_json({"type": "camera_mode", "enabled": True})
        ws.send_json({"type": "text", "text": question})
        message, _ = drain(ws, lambda e: e["type"] in ("speech", "request_frame", "error"))
        assert message["type"] == "speech"
        assert expected in "".join(spoken)


def test_mobile_call_requests_fresh_phone_location_and_waits_for_farewell_playback(factory):
    app, c = factory(lambda request: pytest.fail("Location and hangup should not need a model"))
    utterances = iter(["我的當前位置在哪裡？", "我先掛了，拜拜。"])
    app.state.voice.transcribe = lambda body: {"text": next(utterances)}
    spoken = []

    def speak(text):
        spoken.append(text)
        return wav_wrap(LOUD * 4)

    app.state.voice.speak = speak
    with c:
        mobile = "/v2/duplex/mobile"
        ready = c.post(mobile, json={"session_id": "legacy", "device_location": True})
        assert ready.is_success
        call = mobile + "/" + ready.json()["session_id"]
        cursor = 0

        def event_of(kind):
            nonlocal cursor
            for _ in range(5):
                response = c.get(call + "/events", params={"after": cursor})
                assert response.is_success
                page = response.json()
                cursor = page["cursor"]
                found = next((e for e in page["events"] if e["type"] == kind), None)
                if found:
                    return found
            pytest.fail(f"No event {kind}")

        def played(event):
            return c.post(call + "/control", json={"type": "playback_ack", "played": True,
                "item_id": event["item_id"], "playback_id": event["playback_id"], "seq": event["seq"]})

        packet = base64.b64encode(LOUD * 18 + SILENT * 36).decode()
        assert c.post(call + "/audio", json={"sequence": 0, "pcm": packet}).is_success
        request = event_of("request_location")
        location = {"purpose": "position", "status": "precise", "latitude": 30.0, "longitude": 110.0,
                    "accuracy_m": 8, "city": "测试市", "address": "测试路",
                    "measured_at": datetime.now(timezone.utc).isoformat()}
        assert c.post(call + "/control", json={"type": "device_location", "id": request["id"], "location": location}).is_success
        reply = event_of("speech")
        assert "测试路" in "".join(spoken)
        assert played(reply).is_success
        assert c.post(call + "/audio", json={"sequence": 1, "pcm": packet}).is_success
        farewell = event_of("speech")
        assert farewell["kind"] == "farewell" and "再见" in "".join(spoken)
        assert c.get(call).is_success
        assert played(farewell).is_success
        assert event_of("call_ended")["reason"] == "user_hangup"
        assert c.get(call).status_code == 404


def test_mobile_call_can_deliver_audio_in_ordered_small_messages(factory):
    import base64

    app, c = factory()
    clip = wav_wrap(LOUD * 18)
    app.state.voice.speak = lambda _: clip
    with c, c.websocket_connect("/v2/duplex/ws") as ws:
        ws.send_json({"type": "auth", "token": "test", "topic_id": "legacy", "routing": "local_only",
                      "mobile_call": True, "segmented_audio": True})
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "text", "text": "请回答四十二。"})
        speech, _ = drain(ws, lambda m: m["type"] == "speech")
        parts = [ws.receive_json() for _ in range(speech.get("audio_parts", 0))]
        assert len(parts) > 1 and speech["audio_base64"] is None
        assert all(part["type"] == "speech_audio" and part["playback_id"] == speech["playback_id"]
                   and part["seq"] == speech["seq"] and part["index"] == index and len(part["audio"]) <= 3072
                   for index, part in enumerate(parts))
        assert base64.b64decode("".join(part["audio"] for part in parts)) == clip
        ws.send_json({"type": "playback_started", "playback_id": speech["playback_id"]})
        drain(ws, is_state("speaking"))
        ws.send_json({"type": "playback_ack", "item_id": speech["item_id"],
                      "playback_id": speech["playback_id"], "seq": speech["seq"], "played": True})
        drain(ws, is_state("idle"))


def test_mobile_http_call_retries_uplink_and_replays_unread_audio(factory, monkeypatch):
    import base64
    import zlib

    app, c = factory()
    fake_voice(app, transcript="请回答四十二。")
    app.state.voice.speak = lambda _: wav_wrap(LOUD * 24)
    monkeypatch.setattr("fairy.duplex.compact_voice", lambda audio: ("audio/wav", audio))
    with c:
        body = {"session_id": "legacy", "timezone": "Asia/Shanghai", "call_id": "mc-" + "a" * 32}
        start = c.post("/v2/duplex/mobile", json=body)
        assert start.status_code == 200
        assert start.json()["type"] == "ready"
        assert start.json()["capabilities"]["audio_deflate"]
        url = "/v2/duplex/mobile/" + start.json()["session_id"]
        original = LOUD * 20 + SILENT * 65
        compressed = zlib.compress(original, wbits=-15)
        audio = {"sequence": 0, "encoding": "deflate", "pcm": base64.b64encode(compressed).decode()}
        assert start.json()["session_id"] == body["call_id"]
        assert c.get(url).json() == start.json()
        for invalid in (compressed[:-1], compressed + compressed, zlib.compress(bytes(64002), wbits=-15)):
            assert c.post(url + "/audio", json={**audio, "pcm": base64.b64encode(invalid).decode()}).status_code == 422
        assert c.post(url + "/audio", json=audio).status_code == 200
        assert c.post("/v2/duplex/mobile", json=body).json() == start.json()
        assert c.post(url + "/audio", json=audio).status_code == 200
        skipped = {**audio, "sequence": 10}
        assert c.post(url + "/audio", json=skipped).status_code == 409
        cursor, speech = 0, None
        for _ in range(16):
            page = c.get(url + "/events", params={"after": cursor}).json()
            if speech := next((row for row in page["events"] if row["type"] == "speech"), None):
                assert c.get(url + "/events", params={"after": cursor}).json()["events"][0] == page["events"][0]
                break
            cursor = page["cursor"]
        assert speech and speech["audio_parts"] > 0
        start_audio = page["cursor"]
        small_page = c.get(url + "/events", params={"after": start_audio}).json()
        batched = c.get(url + "/events", params={"after": start_audio, "audio_batch": True}).json()
        assert len(small_page["events"]) == 2
        assert len(batched["events"]) == 4
        assert batched["events"][:2] == small_page["events"]
        assert batched["cursor"] == start_audio + len(batched["events"])
        assert all(event["type"] == "speech_audio" and event["playback_id"] == speech["playback_id"]
                   for event in batched["events"])
        assert c.get("/v2/conversation/messages").json()["messages"] == []
        assert c.delete(url).status_code == 200
        assert c.get(url + "/events").status_code == 404


def test_mobile_call_orders_compact_audio_and_keeps_samples_for_asr(factory):
    import base64

    app, c = factory()
    received = []

    def transcribe(body):
        received.append(base64.b64decode(body.audio_base64))
        return {"text": "请回答四十二。"}

    app.state.voice.transcribe = transcribe
    app.state.voice.speak = lambda _: wav_wrap(LOUD * 10)
    with c:
        ready = c.post("/v2/duplex/mobile", json={"session_id": "legacy"}).json()
        assert ready["capabilities"]["audio_mulaw_8k"]
        url = "/v2/duplex/mobile/" + ready["session_id"]

        def upload(sequence, frames):
            return c.post(url + "/audio", json={"sequence": sequence, "encoding": "mulaw_8k",
                                                "pcm": base64.b64encode(frames).decode()})

        assert upload(1, bytes([255]) * 4800).status_code == 200
        assert upload(1, bytes([255]) * 4800).status_code == 200
        assert not received
        assert upload(0, bytes([183]) * 3200).status_code == 200
        cursor = 0
        for _ in range(12):
            page = c.get(url + "/events", params={"after": cursor}).json()
            cursor = page["cursor"]
            if any(event["type"] == "speech" for event in page["events"]):
                break
        assert len(received) == 1
        assert wav_wrap(frame(3004) * 20 + SILENT * 30) == received[0]


def test_mobile_http_video_uses_spoken_input_and_returns_audio(factory):
    import base64
    import json

    seen_images = []

    def model(request):
        messages = json.loads(request.content).get("messages", [])
        seen_images.extend(messages[-1].get("images", []) if messages else [])
        return local("我看到红色。")

    app, c = factory(model)
    fake_voice(app, transcript="眼前是什么颜色？")
    app.state.voice.speak = lambda _: wav_wrap(LOUD * 10)
    image = base64.b64encode(b"\xff\xd8\xffcamera\xff\xd9").decode()
    with c:
        ready = c.post("/v2/duplex/mobile", json={"session_id": "legacy"}).json()
        url = "/v2/duplex/mobile/" + ready["session_id"]
        assert c.post(url + "/control", json={"type": "camera_mode", "enabled": True}).status_code == 200
        audio = base64.b64encode(LOUD * 15 + SILENT * 35).decode()
        assert c.post(url + "/audio", json={"sequence": 0, "pcm": audio}).status_code == 200
        cursor = 0
        for _ in range(16):
            page = c.get(url + "/events", params={"after": cursor}).json()
            cursor = page["cursor"]
            for event in page["events"]:
                if event["type"] == "request_frame":
                    time.sleep(4.2)  # Capture and relay can outlast the WebSocket deadline.
                    frame = {"type": "camera_frame", "id": event["id"], "jpeg": image}
                    assert c.post(url + "/control", json=frame).status_code == 200
                elif event["type"] == "error":
                    pytest.fail(event["detail"])
                elif event["type"] == "speech_audio":
                    assert seen_images == [image]
                    assert c.get("/v2/conversation/messages").json()["messages"] == []
                    return
        pytest.fail("No audio returned after the camera frame")


def drain(ws, predicate, cap=60):
    seen = []
    for _ in range(cap):
        msg = ws.receive_json()
        seen.append(msg)
        if predicate(msg):
            return msg, seen
    raise AssertionError(f"predicate never matched; saw {seen}")


def is_state(state):
    return lambda m: m.get("type") == "state" and m.get("state") == state


def wait_work(c, work_id, state, timeout=8.0):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        r = c.get("/v2/duplex/works")
        assert r.status_code == 200
        last = r.json()
        for view in last:
            if view["id"] == work_id and view.get("state") == state:
                return view
        time.sleep(0.05)
    raise AssertionError(f"work {work_id} never reached {state}; last={last}")


# ---------- unit: VAD / sentence splitting / WAV ----------

def test_vad_onset_offset_and_discard():
    vad = EnergyVad()
    assert vad.push(SILENT * 10) == []
    assert vad.push(LOUD * 15) == [{"event": "speech_start", "duration_ms": 40}]
    assert vad.push(SILENT * 35) == [
        {"event": "speech_end", "duration_ms": 900, "voiced_ms": 300}
    ]
    short = EnergyVad()
    assert short.push(LOUD * 5) == [{"event": "speech_start", "duration_ms": 40}]
    assert short.push(SILENT * 35) == [
        {"event": "speech_discarded", "duration_ms": 700, "voiced_ms": 100}
    ]


def test_vad_buffers_partial_frames():
    vad = EnergyVad()
    assert vad.push(LOUD[:320]) == []
    assert vad.push(LOUD[320:] + LOUD * 2) == [
        {"event": "speech_start", "duration_ms": 40}
    ]


def test_split_sentences_and_wav():
    assert split_sentences("本地回答") == ["本地回答"]
    assert [len(s) for s in split_sentences("a" * 300)] == [120, 120, 60]
    assert split_sentences("Hello world. This is a test sentence.") == [
        "Hello world.", "This is a test sentence."
    ]
    assert split_sentences("好。好的。") == ["好。好的。"]
    assert split_sentences("") == []
    assert len(wav_wrap(b"\x00\x01\x02")) == 46  # odd tail dropped, 44-byte header


# ---------- WebSocket auth ----------

def test_ws_accepts_private_client_on_configured_lan_host(factory, monkeypatch):
    monkeypatch.setenv("FAIRY_ALLOW_LAN", "1")
    monkeypatch.setenv("FAIRY_ALLOWED_HOSTS", "fairy.example")
    app, _ = factory()
    with TestClient(app, client=("192.168.1.24", 40000)) as client:
        with client.websocket_connect("wss://fairy.example/ws/v1/chat",
                                      headers={"origin": "https://fairy.example"}) as ws:
            ws.send_json({"type": "auth", "token": "test"})
            assert ws.receive_json()["type"] == "ready"


def test_ws_rejects_wrong_token(factory):
    _, c = factory()
    with c:
        with pytest.raises(WebSocketDisconnect) as exc:
            with c.websocket_connect("/v2/duplex/ws") as ws:
                ws.send_json({"type": "auth", "token": "wrong"})
                ws.receive_json()
        assert exc.value.code == 4401


def test_ws_requires_auth_first(factory):
    _, c = factory()
    with c:
        with pytest.raises(WebSocketDisconnect) as exc:
            with c.websocket_connect("/v2/duplex/ws") as ws:
                ws.send_json({"type": "text", "text": "你好"})
                ws.receive_json()
        assert exc.value.code == 4401


def test_ws_rejects_foreign_origin(factory):
    _, c = factory()
    with c:
        with pytest.raises(WebSocketDisconnect) as exc:
            with c.websocket_connect(
                "/v2/duplex/ws", headers={"origin": "http://evil.example"}
            ) as ws:
                ws.send_json({"type": "auth", "token": "test"})
                ws.receive_json()
        assert exc.value.code == 4403


def test_ws_closes_when_paired_device_is_revoked(factory):
    _, c = factory()
    with c:
        device = post(c, "devices", {"name": "语音测试设备"}, key="duplex-device").json()
        with c.websocket_connect("/v2/duplex/ws") as ws:
            ws.send_json({"type": "auth", "token": device["token"]})
            assert ws.receive_json()["type"] == "ready"
            assert c.post(f"/v2/devices/{device['id']}/revoke").status_code == 200
            with pytest.raises(WebSocketDisconnect) as exc:
                ws.receive_json()
            assert exc.value.code == 4401


def test_ws_ready_and_protocol_edges(factory):
    app, c = factory()
    fake_voice(app)
    with c:
        with c.websocket_connect("/v2/duplex/ws") as ws:
            ready = auth(ws)
            assert ready["session_id"].startswith("dx-")
            assert ready["state"] == "idle"
            assert ready["capabilities"]["barge_in"] is True
            ws.send_json({"type": "ping"})
            assert ws.receive_json()["type"] == "pong"
            ws.send_json({"type": "text", "text": "  "})
            msg, _ = drain(ws, lambda m: m.get("type") == "error")
            assert msg["detail"] == "empty_text"
            ws.send_json({"type": "nonsense"})
            msg, _ = drain(ws, lambda m: m.get("type") == "error")
            assert msg["detail"] == "unknown_message_type"
            ws.send_bytes(b"\x00" * 65537)
            msg, _ = drain(ws, lambda m: m.get("type") == "error")
            assert msg["detail"] == "audio_chunk_too_large"


# ---------- turns ----------

def test_text_turn_speech_and_ack(factory):
    app, c = factory()
    fake_voice(app)
    with c:
        with c.websocket_connect("/v2/duplex/ws") as ws:
            auth(ws)
            ws.send_json({"type": "text", "text": "你好"})
            reply, seen = drain(ws, lambda m: m.get("type") == "reply")
            assert reply["text"] == "本地回答"
            assert reply["turn_id"]
            assert any(is_state("thinking")(m) for m in seen)
            speech, seen = drain(ws, lambda m: m.get("type") == "speech")
            assert speech["kind"] == "reply"
            assert speech["total"] == 1 and speech["final"] is True
            assert speech["audio_base64"] is not None
            assert any(is_state("speaking")(m) for m in seen)
            ws.send_json({
                "type": "playback_ack", "item_id": speech["item_id"],
                "seq": 0, "played": True,
            })
            drain(ws, is_state("idle"))


def test_mobile_pcm_call_stays_local_in_selected_topic(factory):
    app, client = factory()
    fake_voice(app)
    with client:
        topic = post(client, "sessions", {"title": "语音话题"}, key="topic").json()["session_id"]
        with client.websocket_connect("/v2/duplex/ws") as ws:
            ws.send_json({"type": "auth", "token": "test", "routing": "local_only", "topic_id": topic})
            ready = ws.receive_json()
            assert ready["type"] == "ready" and ready["routing"] == "local_only" and ready["topic_id"] == topic
            ws.send_bytes(LOUD * 15)
            ws.send_bytes(SILENT * 35)
            reply, _ = drain(ws, lambda message: message["type"] == "reply")
            assert reply["text"] == "本地回答"
            turn = next(row for row in client.get("/v2/turns").json() if row["id"] == reply["turn_id"])
            assert turn["cognition"]["perception"]["channel"] == "audio"
            assert turn["routing"] == "local_only" and turn["session_id"] == topic
            assert [message["content"] for message in client.get(f"/v2/sessions/{topic}/messages").json()] == [
                "我喜欢温水", "本地回答"
            ]


@pytest.mark.parametrize("topic,routing,code", [("missing", "local_only", 4404), ("legacy", "auto", 4400)])
def test_mobile_call_rejects_invalid_topic_or_routing(factory, topic, routing, code):
    _, client = factory()
    with client, client.websocket_connect("/v2/duplex/ws") as ws:
        ws.send_json({"type": "auth", "token": "test", "routing": routing, "topic_id": topic})
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()
        assert exc.value.code == code


def test_tts_failure_falls_back_to_text(factory):
    app, c = factory()
    fake_voice(app)

    def broken_speak(text):
        raise HTTPException(503, "local_tts_unavailable")

    app.state.voice.speak = broken_speak
    with c:
        with c.websocket_connect("/v2/duplex/ws") as ws:
            auth(ws)
            ws.send_json({"type": "text", "text": "你好"})
            speech, _ = drain(ws, lambda m: m.get("type") == "speech")
            assert speech["audio_base64"] is None
            assert speech["text"] == "本地回答"
            ws.send_json({
                "type": "playback_ack", "item_id": speech["item_id"],
                "seq": 0, "played": True,
            })
            drain(ws, is_state("idle"))


def test_audio_turn_transcribes_and_answers(factory):
    app, c = factory()
    fake_voice(app)
    with c:
        with c.websocket_connect("/v2/duplex/ws") as ws:
            auth(ws)
            ws.send_bytes(LOUD * 15)
            _, seen = drain(
                ws, lambda m: m.get("type") == "vad" and m.get("event") == "speech_start"
            )
            assert any(is_state("listening")(m) for m in seen)
            ws.send_bytes(SILENT * 35)
            end, _ = drain(
                ws, lambda m: m.get("type") == "vad" and m.get("event") == "speech_end"
            )
            assert end["voiced_ms"] == 300
            transcript, _ = drain(ws, lambda m: m.get("type") == "transcript")
            assert transcript["text"] == "我喜欢温水"
            reply, _ = drain(ws, lambda m: m.get("type") == "reply")
            assert reply["text"] == "本地回答"
            speech, _ = drain(ws, lambda m: m.get("type") == "speech")
            ws.send_json({
                "type": "playback_ack", "item_id": speech["item_id"],
                "seq": 0, "played": True,
            })
            drain(ws, is_state("idle"))


def test_asr_failure_returns_idle(factory):
    app, c = factory()
    fake_voice(app)

    def broken_transcribe(body):
        raise HTTPException(503, "local_asr_not_configured")

    app.state.voice.transcribe = broken_transcribe
    with c:
        with c.websocket_connect("/v2/duplex/ws") as ws:
            auth(ws)
            ws.send_bytes(LOUD * 15)
            ws.send_bytes(SILENT * 35)
            err, _ = drain(ws, lambda m: m.get("type") == "asr_error")
            assert err["detail"] == "local_asr_not_configured"
            drain(ws, is_state("idle"))


def test_short_burst_is_backchannel_not_barge_in(factory):
    app, c = factory()
    fake_voice(app)
    with c:
        with c.websocket_connect("/v2/duplex/ws") as ws:
            auth(ws)
            ws.send_json({"type": "text", "text": "你好"})
            speech, _ = drain(ws, lambda m: m.get("type") == "speech")
            for _ in range(5):  # 100ms voiced burst, below the 500ms threshold
                ws.send_bytes(LOUD)
            for _ in range(7):
                ws.send_bytes(SILENT * 5)
            back, seen = drain(ws, lambda m: m.get("type") == "backchannel")
            assert back["duration_ms"] == 700
            assert any(
                m.get("type") == "vad" and m.get("event") == "speech_discarded"
                for m in seen
            )
            assert not any(m.get("type") == "stop_playback" for m in seen)
            assert not any(is_state("listening")(m) for m in seen)
            ws.send_json({
                "type": "playback_ack", "item_id": speech["item_id"],
                "seq": 0, "played": True,
            })
            drain(ws, is_state("idle"))


def test_barge_in_stops_playback_and_starts_new_turn(factory):
    app, c = factory()
    fake_voice(app)
    with c:
        with c.websocket_connect("/v2/duplex/ws") as ws:
            auth(ws)
            ws.send_json({"type": "text", "text": "你好"})
            first, _ = drain(ws, lambda m: m.get("type") == "speech")
            for _ in range(5):  # 500ms of real speech interrupts playback
                ws.send_bytes(LOUD * 5)
            stop, _ = drain(ws, lambda m: m.get("type") == "stop_playback")
            assert stop["item_id"] == first["item_id"]
            drain(ws, is_state("listening"))  # listening follows stop_playback
            ws.send_bytes(SILENT * 35)
            end, seen = drain(
                ws, lambda m: m.get("type") == "vad" and m.get("event") == "speech_end"
            )
            assert end["voiced_ms"] == 500 and end["duration_ms"] == 1100
            assert not any(m.get("type") == "stop_playback" for m in seen)
            transcript, _ = drain(ws, lambda m: m.get("type") == "transcript")
            assert transcript["text"] == "我喜欢温水"
            second, _ = drain(ws, lambda m: m.get("type") == "speech")
            assert second["item_id"] != first["item_id"]
            ws.send_json({
                "type": "playback_ack", "item_id": second["item_id"],
                "seq": 0, "played": True,
            })
            drain(ws, is_state("idle"))


# ---------- background work: completion is not delivery ----------

def test_delegation_delivers_only_after_playback_ack(factory):
    app, c = factory()
    fake_voice(app)
    app.state.duplex.poll_interval = 0.05
    with c:
        with c.websocket_connect("/v2/duplex/ws") as ws:
            auth(ws)
            ws.send_json({"type": "delegate", "text": "帮我整理一份周报"})
            work_msg, _ = drain(ws, lambda m: m.get("type") == "work")
            work = work_msg["work"]
            assert work["state"] == "QUEUED"
            speech, seen = drain(
                ws, lambda m: m.get("type") == "speech" and m["kind"] == "work"
            )
            assert speech["item_id"] == work["id"]
            assert speech["text"].startswith("你之前让我处理的事有结果了：")
            assert any(is_state("speaking")(m) for m in seen)
            ws.send_json({
                "type": "playback_ack", "item_id": work["id"],
                "seq": 0, "played": True,
            })
            drain(ws, is_state("idle"))
            view = wait_work(c, work["id"], "DELIVERED")
            assert view["delivered_at"]
            assert view["result"]["reply"] == "本地回答"


@pytest.mark.parametrize("interrupt", [False, True])
def test_delegation_waits_for_busy_origin(factory, interrupt):
    app, c = factory()
    fake_voice(app)
    app.state.duplex.poll_interval = 0.05
    with c, c.websocket_connect("/v2/duplex/ws") as origin:
        auth(origin)
        with c.websocket_connect("/v2/duplex/ws") as other:
            auth(other)
            origin.send_json({"type": "text", "text": "你好"})
            reply, _ = drain(origin, lambda m: m.get("type") == "speech")
            origin.send_json({"type": "delegate", "text": "帮我整理一份周报"})
            work = drain(origin, lambda m: m.get("type") == "work")[0]["work"]
            wait_work(c, work["id"], "COMPLETED")
            if interrupt:
                origin.send_json({"type": "interrupt"})
                drain(origin, lambda m: m.get("type") == "stop_playback")
                drain(origin, is_state("idle"))
            else:
                origin.send_json({
                    "type": "playback_ack", "item_id": reply["item_id"],
                    "playback_id": reply["playback_id"], "seq": 0, "played": True,
                })
            speech, _ = drain(origin, lambda m: m.get("type") == "speech" and m["kind"] == "work")
            assert speech["item_id"] == work["id"]
            origin.send_json({
                "type": "playback_ack", "item_id": work["id"],
                "playback_id": speech["playback_id"], "seq": 0, "played": True,
            })
            wait_work(c, work["id"], "DELIVERED")


def test_interrupted_work_is_redelivered(factory):
    app, c = factory()
    fake_voice(app)
    app.state.duplex.poll_interval = 0.05
    with c:
        with c.websocket_connect("/v2/duplex/ws") as ws:
            auth(ws)
            ws.send_json({"type": "delegate", "text": "帮我整理一份周报"})
            work = drain(ws, lambda m: m.get("type") == "work")[0]["work"]
            first, _ = drain(ws, lambda m: m.get("type") == "speech" and m["kind"] == "work")
            ws.send_json({"type": "interrupt"})
            stop, _ = drain(ws, lambda m: m.get("type") == "stop_playback")
            assert stop["item_id"] == work["id"]
            assert stop["playback_id"] == first["playback_id"]
            drain(ws, is_state("idle"))
            speech, _ = drain(
                ws, lambda m: m.get("type") == "speech" and m["kind"] == "work"
            )
            assert speech["item_id"] == work["id"]
            assert speech["playback_id"] != first["playback_id"]
            ack = {"type": "playback_ack", "item_id": work["id"], "seq": 0}
            ws.send_json({**ack, "playback_id": first["playback_id"], "played": False})
            ws.send_json({**ack, "playback_id": speech["playback_id"], "seq": -1, "played": True})
            ws.send_json({**ack, "playback_id": speech["playback_id"], "played": "false"})
            ws.send_json({"type": "ping"})
            assert ws.receive_json() == {"type": "pong"}
            wait_work(c, work["id"], "DELIVERING")
            ws.send_json({**ack, "playback_id": speech["playback_id"], "played": True})
            drain(ws, is_state("idle"))
            wait_work(c, work["id"], "DELIVERED")


def test_cancel_completed_work(factory):
    app, c = factory()
    fake_voice(app)
    app.state.duplex.poll_interval = 0.05
    with c:
        with c.websocket_connect("/v2/duplex/ws") as ws:
            auth(ws)
            ws.send_json({"type": "delegate", "text": "帮我整理一份周报"})
            work = drain(ws, lambda m: m.get("type") == "work")[0]["work"]
        # session closed: work completes but cannot be delivered
        wait_work(c, work["id"], "COMPLETED")
        r = c.post(f"/v2/duplex/works/{work['id']}/cancel")
        assert r.status_code == 200
        assert r.json()["state"] == "CANCELLED"
        assert c.post(f"/v2/duplex/works/{work['id']}/cancel").status_code == 409


def test_work_state_recovery_after_restart(factory):
    app1, _ = factory()
    seeds = {
        " queued-task": "QUEUED",
        "running-task": "RUNNING",
        "delivering-task": "DELIVERING",
        "cancelling-task": "CANCELLING",
        "delivered-task": "DELIVERED",
        "completed-task": "COMPLETED",
    }
    with app1.state.db.tx() as s:
        for text, state in seeds.items():
            app1.state.db.add(s, "owner", "duplex_work", {
                "text": text, "state": state, "origin_session": "dx-old",
            })
    app2, c2 = factory()  # same schema; create_app runs recovery
    r = c2.get("/v2/duplex/works")
    assert r.status_code == 200
    views = {v["text"]: v for v in r.json()}
    for text in (" queued-task", "running-task", "cancelling-task"):
        assert views[text]["state"] == "FAILED"
        assert views[text]["error"] == "process_restarted"
    assert views["delivering-task"]["state"] == "COMPLETED"
    assert views["delivered-task"]["state"] == "DELIVERED"
    assert views["completed-task"]["state"] == "COMPLETED"


# ---------- evolution: behavioral contrasts and composition ----------

def _experiment_payload(name, cand_a, cand_b):
    return {
        "name": name,
        "baseline": "baseline",
        "cases": [
            {"input": "案例甲", "required_terms": ["甲要点"]},
            {"input": "案例乙", "required_terms": ["乙要点"]},
            {"input": "案例丙", "required_terms": ["丙要点"]},
        ],
        "candidates": [
            {"name": "baseline", "outputs": ["无关甲", "无关乙", "含丙要点"]},
            {"name": "cand_a", "outputs": cand_a},
            {"name": "cand_b", "outputs": cand_b},
        ],
    }


def test_evolution_contrasts_compose_and_release(factory):
    _, c = factory()
    payload = _experiment_payload(
        "组合建议实验",
        ["含甲要点", "无关乙", "含丙要点"],
        ["无关甲", "含乙要点", "含丙要点"],
    )
    r = post(c, "evolution/experiments", payload, key="exp-compose")
    assert r.status_code == 200
    exp = r.json()
    assert exp["status"] == "evaluated"
    assert exp["runtime_changed"] is False
    assert exp["scoring_immutable"] is True
    scores = {row["name"]: row["score"] for row in exp["results"]}
    assert scores["baseline"] == pytest.approx(1 / 3)
    assert scores["cand_a"] == pytest.approx(2 / 3)
    assert scores["cand_b"] == pytest.approx(2 / 3)
    assert exp["contrasts"]["cand_a"] == {
        "gained": ["案例甲"], "regressed": [],
        "both_pass": ["案例丙"], "both_fail": ["案例乙"],
    }
    assert exp["contrasts"]["cand_b"]["gained"] == ["案例乙"]
    assert exp["contrasts"]["cand_b"]["both_fail"] == ["案例甲"]
    assert exp["compose_suggestion"] == {
        "candidates": ["cand_a", "cand_b"],
        "case_sources": {"cand_a": ["案例甲"], "cand_b": ["案例乙"]},
        "rationale": "disjoint_gains_no_regressions",
    }
    assert exp["winner"] == "cand_a"  # first max wins the tie
    assert exp["recommendation"] == "review_candidate"

    eid = exp["id"]
    assert c.post(
        f"/v2/evolution/experiments/{eid}/approve", json={"candidate": "cand_a"}
    ).status_code == 200
    assert c.post(f"/v2/evolution/experiments/{eid}/release").status_code == 200
    lessons = c.get("/v2/evolution/lessons").json()
    adoption = [item for item in lessons if item["kind"] == "adoption"]
    assert len(adoption) == 1
    assert adoption[0]["evidence"]["gained"] == ["案例甲"]

    assert c.post(f"/v2/evolution/experiments/{eid}/rollback").status_code == 200
    lessons = c.get("/v2/evolution/lessons").json()
    assert len(lessons) == 2
    assert {item["kind"] for item in lessons} == {"adoption", "caution"}

    again = _experiment_payload(
        "后续实验",
        ["含甲要点", "无关乙", "含丙要点"],
        ["无关甲", "含乙要点", "含丙要点"],
    )
    r2 = post(c, "evolution/experiments", again, key="exp-compose-2")
    assert r2.status_code == 200
    assert r2.json()["prior_lessons"]


def test_evolution_compares_repeated_prompts_and_skips_overlapping_candidate(factory):
    _, c = factory()
    payload = _experiment_payload(
        "重叠候选实验",
        ["含甲要点", "无关乙", "含丙要点"],
        ["无关甲", "含乙要点", "含丙要点"],
    )
    payload["cases"][2]["input"] = payload["cases"][0]["input"]
    payload["candidates"].insert(1, {
        "name": "overlap", "outputs": ["含甲要点", "含乙要点", "含丙要点"],
    })
    for index in range(2):
        r = post(c, "evolution/experiments", payload, key=f"exp-overlap-{index}")
        assert r.status_code == 200
        exp = r.json()
        assert exp["contrasts"]["cand_a"] == {
            "gained": ["案例甲"], "regressed": [],
            "both_pass": ["案例甲"], "both_fail": ["案例乙"],
        }
        assert exp["compose_suggestion"]["candidates"] == ["cand_a", "cand_b"]
        payload["candidates"].reverse()


def test_evolution_regressions_block_composition(factory):
    _, c = factory()
    payload = _experiment_payload(
        "回退守卫实验",
        ["含甲要点", "无关乙", "无关丙"],
        ["无关甲", "含乙要点", "无关丙"],
    )
    r = post(c, "evolution/experiments", payload, key="exp-guard")
    assert r.status_code == 200
    exp = r.json()
    assert exp["contrasts"]["cand_a"]["regressed"] == ["案例丙"]
    assert exp["compose_suggestion"] is None
    assert exp["winner"] == "baseline"
    assert exp["recommendation"] == "keep_baseline"
    r = c.post(
        f"/v2/evolution/experiments/{exp['id']}/approve",
        json={"candidate": "cand_a"},
    )
    assert r.status_code == 409


@pytest.mark.parametrize("outcome,expected", [("displayed", "DISPLAYED"), ("failed", "PLAYBACK_FAILED")])
def test_unplayed_work_keeps_result_without_audio_delivery(factory, outcome, expected):
    app, c = factory()
    fake_voice(app)
    if outcome == "displayed":
        def unavailable(_):
            raise HTTPException(503, "no_audio")
        app.state.voice.speak = unavailable
    with c, c.websocket_connect("/v2/duplex/ws") as ws:
        auth(ws)
        ws.send_json({"type": "delegate", "text": "fixture work"})
        work = drain(ws, lambda m: m.get("type") == "work")[0]["work"]
        speech = drain(ws, lambda m: m.get("type") == "speech")[0]
        ws.send_json({"type": "playback_ack", "item_id": work["id"], "playback_id": speech["playback_id"],
                      "seq": speech["seq"], "played": False, "outcome": outcome})
        assert wait_work(c, work["id"], expected)["result"]["reply"]


def test_private_video_requests_current_frame_and_routes_it_to_local_vision(factory):
    import base64
    import json
    image = base64.b64encode(b"\xff\xd8\xffcamera\xff\xd9").decode()
    vision_calls = []
    def model(request):
        body = json.loads(request.content)
        if body.get("messages", [{}])[-1].get("images"):
            vision_calls.append(body)
        return local("我看到红色。")
    app, client = factory(model)
    fake_voice(app, transcript="眼前是什么颜色？")
    with client.websocket_connect("/v2/duplex/ws") as ws:
        ws.send_json({"type": "auth", "token": "test", "topic_id": "legacy", "routing": "local_only"})
        assert ws.receive_json()["capabilities"]["camera_frames"]
        ws.send_json({"type": "camera_mode", "enabled": True})
        ws.send_bytes(LOUD * 32)
        ws.send_bytes(SILENT * 35)
        request, _ = drain(ws, lambda m: m["type"] == "request_frame")
        ws.send_json({"type": "camera_frame", "id": "stale", "jpeg": ""})
        ws.send_json({"type": "camera_frame", "id": request["id"], "jpeg": image})
        reply, _ = drain(ws, lambda m: m["type"] in ("reply", "error"))
        assert reply.get("text") == "我看到红色。", reply
        assert len(vision_calls) == 1
        assert vision_calls[0]["model"] == "qwen3-vl:4b-instruct"
        assert vision_calls[0]["messages"][-1]["images"] == [image]
        assert image not in client.get("/v2/sessions/legacy/messages").text


def test_camera_call_uses_local_contact_status_without_requesting_an_image(factory):
    app, client = factory()
    fake_voice(app, transcript="你不会自己来找我吗")
    with client.websocket_connect("/v2/duplex/ws") as ws:
        ws.send_json({"type": "auth", "token": "test", "topic_id": "legacy", "routing": "local_only"})
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "camera_mode", "enabled": True})
        ws.send_bytes(LOUD * 32)
        ws.send_bytes(SILENT * 35)
        event, _ = drain(ws, lambda m: m["type"] in ("request_frame", "error", "reply"))
        assert event["type"] == "reply" and "已关闭" in event["text"]
        assert event["route"]["provider"] == "capabilities"


def test_video_http_fallback_uses_the_same_local_vision_path(factory):
    import base64
    import json

    image = base64.b64encode(b"\xff\xd8\xffcamera\xff\xd9").decode()
    frames = []

    def model(request):
        messages = json.loads(request.content).get("messages", [{}])
        frames.extend(messages[-1].get("images") or [])
        return local("我看到红色。")

    _, client = factory(model)
    response = client.post("/v2/duplex/frame", headers={"Idempotency-Key": "frame"},
                           json={"text": "看看当前画面", "session_id": "legacy", "jpeg": image})
    assert response.status_code == 200
    assert response.json()["reply"] == "我看到红色。"
    assert frames == [image]
    assert image not in client.get("/v2/sessions/legacy/messages").text
    repeat = client.post("/v2/duplex/frame", headers={"Idempotency-Key": "frame"},
                         json={"text": "看看当前画面", "session_id": "legacy", "jpeg": image})
    assert repeat.json()["id"] == response.json()["id"] and frames == [image]
    assert client.post("/v2/duplex/frame", headers={"Idempotency-Key": "bad-frame"},
                       json={"text": "看看", "session_id": "legacy", "jpeg": "Zm9v"}).status_code == 422


def test_native_call_uses_phone_speech_without_waiting_for_server_audio(factory):
    app, client = factory(lambda request: local("四十二。"))
    server_synthesis = []
    app.state.voice.speak = lambda text: server_synthesis.append(text) or b"RIFFfake"
    with client.websocket_connect("/v2/duplex/ws") as ws:
        ws.send_json({"type": "auth", "token": "test", "topic_id": "legacy",
                      "routing": "local_only", "client_speech": True})
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "text", "text": "请回答四十二"})
        speech, _ = drain(ws, lambda frame: frame["type"] == "speech")
        assert speech["text"] and speech["audio_base64"] is None and server_synthesis == []
        ws.send_json({"type": "playback_ack", "item_id": speech["item_id"], "seq": speech["seq"],
                      "playback_id": speech["playback_id"], "played": True, "outcome": "played"})
        assert drain(ws, is_state("idle"))[0]["state"] == "idle"


def test_video_rejects_missing_frame_instead_of_guessing(factory):
    _, client = factory()
    with client.websocket_connect("/v2/duplex/ws") as ws:
        ws.send_json({"type": "auth", "token": "test", "topic_id": "legacy", "routing": "local_only"})
        ws.receive_json()
        ws.send_json({"type": "camera_mode", "enabled": True})
        ws.send_json({"type": "text", "text": "看看画面"})
        req, _ = drain(ws, lambda m: m["type"] == "request_frame")
        ws.send_json({"type": "camera_frame", "id": req["id"], "jpeg": "bad"})
        error, _ = drain(ws, lambda m: m["type"] == "error")
        assert error["detail"] == "camera_frame_unavailable"

@pytest.mark.parametrize("question", [
    "你知道我所处的地点吗？",
    "你能告訴我，我現在處在哪裡嗎？",
    "Fairy，查一下我现在所在的位置。",
])
def test_live_call_understands_natural_phone_location_requests(question):
    from fairy.call_intents import call_intent

    assert call_intent(question) == "phone_position"


def test_live_call_does_not_request_location_for_general_conversation():
    from fairy.call_intents import call_intent

    for question in ("你了解我所在的城市历史吗？", "别获取我现在的位置", "可以把我的位置发给别人吗"):
        assert call_intent(question) is None


def test_mobile_call_summaries_share_the_visible_timeline(factory):
    from uuid import uuid4

    app, c = factory()
    with c:
        mobile = "/v2/duplex/mobile"
        history = "/v2/conversation/messages"

        def start(mode, summary_id):
            result = c.post(mobile, json={"session_id": "legacy", "call_mode": mode, "history_id": str(summary_id)})
            assert result.is_success, result.text
            return mobile + "/" + result.json()["session_id"]

        def microphone(call):
            silent = base64.b64encode(SILENT * 12).decode()
            assert c.post(call + "/audio", json={"sequence": 0, "pcm": silent}).is_success

        video_id = uuid4()
        call = start("video", video_id)
        microphone(call)
        assert c.get(history).json()["messages"] == []
        assert c.delete(call, params={"interrupted": "true"}).is_success
        call = start("video", video_id)
        microphone(call)
        assert c.delete(call).is_success
        assert c.delete(call).status_code == 404
        assert c.delete(start("voice", uuid4())).is_success

        rows = c.get(history).json()["messages"]
        assert [row["type"] for row in rows] == ["call_video", "call_voice"]
        assert rows[0]["content"].startswith("视频通话 · ")
        assert rows[1]["content"] == "语音通话 · 已取消"
        assert all(row["media_ref"] is None and row["asr_text"] is None for row in rows)
        assert c.get("/v2/turns").json() == []
        assert c.delete("/v2/sessions/legacy/messages/" + rows[0]["msg_id"]).is_success
        assert len(c.get(history).json()["messages"]) == 1
