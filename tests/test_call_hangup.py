"""A short, explicit hang-up must survive VAD, playback and mobile event backlog."""
import asyncio
import base64
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from fairy.call_intents import call_intent
from fairy.duplex import DuplexSession
from fairy.mobile_duplex import MobileCall, MobileCallStart
from tests.test_duplex import LOUD, SILENT, factory, wav_wrap


@pytest.mark.parametrize("words", [
    "挂断", "掛斷。", "掛 斷！", "好，請幫我掛斷電話。", "挂段", "掛短。", "卦断",
    "挂，断。", "挂断，挂断！", "我先掛了，拜拜。", "Fairy，结束视频通话", "请挂电话吧。", "刮斷。",
])
def test_full_hangup_phrase(words):
    assert call_intent(words) == "hang_up"


@pytest.mark.parametrize("words", [
    "不要挂断", "别掛斷！", "怎么挂断？", "挂断吗？", "刚才你为什么没有挂断",
    "我说挂断的时候再挂", "你能帮我挂断吗", "请不要挂段", "“挂断”", "挂单", "嗯", "拜拜",
    "不要刮斷", "怎麼刮斷", "把绳子刮断了", "刮断了",
])
def test_hangup_mentions_and_uncertain_speech_do_not_end_a_call(words):
    assert call_intent(words) != "hang_up"


def call_with_asr(transcript):
    events = []
    end = asyncio.Event()
    voice = SimpleNamespace(transcribe=Mock(return_value=transcript))
    runtime = SimpleNamespace(db=object(), voice=voice, sessions=set(), turn_gate=asyncio.Lock(), run_turn=AsyncMock())

    async def send(event):
        events.append(event)
        if event.get("kind") == "farewell":
            call.ack(event["item_id"], event["seq"], True, event["playback_id"])
        if event["type"] == "call_ended":
            end.set()

    call = DuplexSession(SimpleNamespace(send_json=send), runtime, "mobile",
                         dict(owner_chat=True, call_only=True, routing="local_only"), segmented_audio=True)
    call._synthesize = lambda _: b"audio"
    return call, events, end


async def pending_reply(call, phase):
    if phase == "playing":
        call.turn_task = asyncio.create_task(call._deliver_reply({"id": "old", "reply": "旧回答"}, 0, 0))
        async with asyncio.timeout(1):
            while not call.playback:
                await asyncio.sleep(0)
        await call.handle_json(dict(type="playback_started", playback_id=call.playback["playback_id"]))
    elif phase == "thinking":
        call.state = "thinking"
        call.turn_task = asyncio.create_task(asyncio.sleep(20))
    return call.turn_task


@pytest.mark.parametrize(("phase", "frames"), [
    ("idle", 8), ("thinking", 10), ("thinking", 19), ("playing", 9), ("playing", 18), ("playing", 32),
])
def test_hangup_preempts_old_answer_without_camera_model_or_desktop(phase, frames, monkeypatch):
    from fairy import desktop_voice
    desktop = Mock(return_value=None)
    monkeypatch.setattr(desktop_voice, "intervene", desktop)

    async def run():
        call, events, ended = call_with_asr({"text": "掛斷。"})
        old = await pending_reply(call, phase)
        try:
            async with call.runtime.turn_gate:
                await call.handle_json(dict(type="camera_mode", enabled=True, generation=1, lens="back"))
                await call.handle_audio(LOUD * frames + SILENT * 33)
                await asyncio.wait_for(ended.wait(), 0.5)
            assert call.closed and not call.camera_enabled
            assert [e["reason"] for e in events if e["type"] == "call_ended"] == ["user_hangup"]
            assert not any(e["type"] in ("request_frame", "request_location") for e in events)
            if phase == "playing":
                assert any(e["type"] == "stop_playback" for e in events)
            call.runtime.run_turn.assert_not_called()
            desktop.assert_not_called()
        finally:
            call.close()
            if old:
                await asyncio.gather(old, return_exceptions=True)

    asyncio.run(run())


@pytest.mark.parametrize("result", [
    {"text": "不要挂断"}, {"text": "怎么挂断"}, {"text": "嗯"}, {"text": "挂断", "partial": True},
    {"text": "挂断", "cloud_used": True}, {"text": "挂断", "provider": "cloud"},
])
def test_short_check_is_bounded_and_cannot_run_other_commands(result):
    async def run():
        call, events, ended = call_with_asr(result)
        old = await pending_reply(call, "playing")
        try:
            await call.handle_audio(LOUD * 5 + SILENT * 32)
            call.runtime.voice.transcribe.assert_not_called()
            for _ in range(6):
                await call.handle_audio(LOUD * 15 + SILENT * 32)
            await asyncio.sleep(0.05)
            call.runtime.voice.transcribe.assert_called_once()
            assert not ended.is_set() and not old.done() and call.state == "speaking"
            assert not any(e["type"] in ("stop_playback", "request_frame") for e in events)
            call.runtime.run_turn.assert_not_called()
        finally:
            call.close()
            await asyncio.gather(old, return_exceptions=True)

    asyncio.run(run())


def test_mobile_terminal_event_overtakes_unread_frames_with_compatible_cursor():
    async def run():
        source, _, _ = call_with_asr({"text": "挂断"})
        registry = SimpleNamespace(duplex=source.runtime, calls={})
        call = MobileCall(registry, None, MobileCallStart(session_id="legacy"))
        try:
            for i in range(60):
                await call.send_json(dict(type="speech_audio", playback_id="old", index=i))
            await call.send_json(dict(type="call_ended", reason="user_hangup"))
            call.session.close()
            for cursor in (0, 12, 60):
                page = await call.page(cursor, audio_batch=True)
                assert page == {"cursor": cursor + 1,
                                "events": [{"type": "call_ended", "reason": "user_hangup"}]}
        finally:
            call.close()
            source.close()
    asyncio.run(run())


def test_short_hangup_without_playback_ack_ends_on_mobile_http(factory):
    app, client = factory(lambda req: pytest.fail("a hang-up needs no model"))
    app.state.voice.transcribe = lambda body: {"text": "掛斷！"}
    app.state.voice.speak = lambda text: wav_wrap(LOUD * 4)
    with client:
        path = "/v2/duplex/mobile"
        start = client.post(path, json={"session_id": "legacy", "call_mode": "video"}).raise_for_status()
        path += "/" + start.json()["session_id"]
        pcm = base64.b64encode(LOUD * 10 + SILENT * 34).decode()
        client.post(path + "/audio", json={"sequence": 0, "pcm": pcm}).raise_for_status()
        cursor = 0
        for _ in range(8):
            page = client.get(path + "/events", params={"after": cursor}).raise_for_status().json()
            assert page["cursor"] - cursor == len(page["events"])
            cursor = page["cursor"]
            if any(e["type"] == "call_ended" for e in page["events"]):
                break
            assert page["events"], "hang-up did not complete within a poll window"
        else:
            pytest.fail("no terminal event")
        assert client.get(path).status_code == 404
        client.post(path + "/control", json={"type": "playback_ack", "played": False}).raise_for_status()
