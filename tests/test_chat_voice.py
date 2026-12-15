import io
import wave

import pytest
from uuid import uuid4

from fastapi import HTTPException
from fastapi.testclient import TestClient

from fairy.app import create_app
from tests.db import postgres_url


def wav():
    out = io.BytesIO()
    with wave.open(out, "wb") as writer:
        writer.setparams((1, 2, 16000, 0, "NONE", ""))
        writer.writeframes(bytes(1024))
    return out.getvalue()


def test_requested_voice_can_be_replayed_from_history(tmp_path, monkeypatch):
    monkeypatch.setenv("FAIRY_FILES_ROOT", str(tmp_path / "files"))
    app = create_app(postgres_url(), token="test")
    spoken = []
    def speak(text):
        spoken.append(text)
        return wav()
    monkeypatch.setattr(app.state.voice, "speak", speak)
    c = TestClient(app, headers={"Authorization": "Bearer test"})
    question = {"text": "你能给我发语音吗", "routing": "local_only"}
    key = {"Idempotency-Key": str(uuid4())}
    turn = c.post("/v2/turns", json=question, headers=key).json()
    assert turn["status"] == "completed"
    assert c.post("/v2/turns", json=question, headers=key).json()["id"] == turn["id"]
    rows = c.get("/v2/sessions/legacy/messages").json()
    assert [row["type"] for row in rows] == ["text", "audio"]
    row = rows[1]
    assert spoken == [row["content"]]
    assert row["media_ref"] == turn["model_route"]["reply_media_ref"]
    audio = c.get("/v2/files/content", params={"path": row["media_ref"]})
    assert audio.content == wav()
    assert [s["session_id"] for s in c.get("/v2/sessions?media=audio").json()] == ["legacy"]
    assert c.post(f'/v2/sessions/legacy/messages/{row["msg_id"]}/asr', json={"asr_text": "误改"}).status_code == 422


def test_voice_failure_keeps_text_and_leaves_no_audio(tmp_path, monkeypatch):
    root = tmp_path / "files"
    monkeypatch.setenv("FAIRY_FILES_ROOT", str(root))
    app = create_app(postgres_url(), token="test")
    def unavailable(_):
        raise HTTPException(503, "fairy_voice_assets_unavailable")
    monkeypatch.setattr(app.state.voice, "speak", unavailable)
    c = TestClient(app, headers={"Authorization": "Bearer test", "Idempotency-Key": str(uuid4())})
    turn = c.post("/v2/turns", json={"text": "发条语音说晚安"}).json()
    assert turn["status"] == "completed"
    assert turn["reply"] == "晚安"
    row = c.get("/v2/sessions/legacy/messages").json()[1]
    assert row["type"] == "text" and row["media_ref"] is None
    assert row["voice_error"] == turn["model_route"]["voice_error"] == "voice_unavailable"
    assert not list(root.rglob("*.wav"))


def test_repeated_chat_greeting_reuses_compact_audio(tmp_path, monkeypatch):
    import sys
    from pathlib import Path

    if sys.platform != "darwin" or not Path("/usr/bin/afconvert").is_file():
        pytest.skip("macOS AAC encoder")
    monkeypatch.setenv("FAIRY_FILES_ROOT", str(tmp_path))
    app = create_app(postgres_url(), token="test")
    original = io.BytesIO()
    with wave.open(original, "wb") as audio:
        audio.setparams((1, 2, 22050, 0, "NONE", ""))
        audio.writeframes(bytes(44_100))
    calls = []

    def speak(text):
        calls.append(text)
        return original.getvalue()

    monkeypatch.setattr(app.state.voice, "speak", speak)
    c = TestClient(app, headers={"Authorization": "Bearer test"})
    refs = set()
    for _ in range(2):
        turn = c.post("/v2/turns", json={"text": "给我发条语音"},
                      headers={"Idempotency-Key": str(uuid4())}).json()
        ref = turn["model_route"]["reply_media_ref"]
        assert ref.endswith(".m4a")
        refs.add(ref)
        response = c.get("/v2/files/content", params={"path": ref})
        assert response.headers["Content-Type"] == "audio/mp4"
        assert response.content[4:8] == b"ftyp"
        assert len(response.content) < len(original.getvalue()) / 4
    assert len(calls) == 1
    assert len(refs) == 2
    old_name = f"Fairy-语音-{uuid4()}.wav"
    (tmp_path / old_name).write_bytes(original.getvalue())
    old = c.get("/v2/files/content", params={"path": old_name})
    optimized = c.get("/v2/files/content", params={"path": old_name},
                      headers={"Accept": "audio/mp4", "Range": "bytes=0-8000000"})
    assert old.content == original.getvalue()
    assert optimized.headers["Content-Type"] == "audio/mp4"
    assert len(optimized.content) < len(old.content) / 4
    first_range = c.get("/v2/files/content", params={"path": old_name},
                        headers={"Accept": "audio/mp4", "Range": "bytes=0-1999"})
    assert first_range.status_code == 206
    assert first_range.headers["Content-Range"] == f"bytes 0-1999/{len(optimized.content)}"
    rest = c.get("/v2/files/content", params={"path": old_name}, headers={
        "Accept": "audio/mp4", "Range": "bytes=2000-", "If-Match": first_range.headers["ETag"],
    })
    assert rest.status_code == 206
    assert first_range.content + rest.content == optimized.content


def test_only_direct_voice_requests_select_audio():
    from fairy.chat_voice import voice_reply_text

    assert voice_reply_text("你能给我发语音吗")
    assert voice_reply_text("请用语音说：晚安，明天见。") == "晚安，明天见。"
    assert voice_reply_text("发条语音说晚安") == "晚安"
    assert voice_reply_text("给我发条语音听一下") == voice_reply_text("给我发条语音")
    assert voice_reply_text("给我发条语音来听听吧")
    for text in ("不要给我发语音", "他问我：你能给我发语音吗", "如何给朋友发语音？", "发语音给小王", "明天提醒我发语音"):
        assert voice_reply_text(text) is None


@pytest.mark.parametrize("tts_ready", [True, False])
def test_singing_question_distinguishes_actual_voice_capabilities(tmp_path, monkeypatch, tts_ready):
    monkeypatch.setenv("FAIRY_FILES_ROOT", str(tmp_path))
    app = create_app(postgres_url(), token="test")
    monkeypatch.setattr(app.state.voice, "status", lambda: {"local_tts": tts_ready, "local_asr": False})
    client = TestClient(app, headers={"Authorization": "Bearer test"})
    turn = client.post("/v2/turns", json={"text": "你会唱歌嘛"},
                       headers={"Idempotency-Key": str(uuid4())}).json()
    assert turn["model_route"]["provider"] == "capabilities"
    assert "唱歌" in turn["reply"]
    assert ("「给我发条语音」" in turn["reply"]) is tts_ready


def test_learning_to_sing_questions_are_not_commands_or_quotes():
    from fairy.chat_capabilities import feature_inquiry
    from fairy.initiative import requested_study

    for words in ("那你可以学习唱歌吗", "你能学唱歌吗？", "那，你能不能自己学会唱歌？",
                  "Fairy，你可不可以学一下怎么唱歌呀？"):
        assert feature_inquiry(words) == "singing_study", words
        assert requested_study(words) is None
    for words in ("他说你可以学习唱歌吗", "翻译：那你可以学习唱歌吗", "别学唱歌了", "你不要学唱歌",
                  "明天提醒我学习唱歌", "你去学一下唱歌", "我可以学习唱歌吗"):
        assert feature_inquiry(words) is None, words
    assert requested_study("你去学一下唱歌") == "唱歌"


def test_singing_study_answer_tracks_learning_and_voice_independently():
    from fairy.chat_capabilities import singing_answer

    for voice in (True, False):
        for study in (True, False):
            reply = singing_answer(voice, study=study, learning_question=True)
            assert "唱歌" in reply and "旋律" in reply
            assert ("本机资料" in reply and "你去学一下唱歌" in reply) is study
            assert ("学习与反思已关闭" in reply) is not study
            assert ("语音合成暂时不可用" in reply) is not voice
            assert "已加入" not in reply


def test_v3_upgrade_preserves_indexed_history_and_enables_voice(tmp_path):
    from sqlalchemy import text
    from fairy.store import Store
    from fairy.migrations import CURRENT_VERSION

    url = postgres_url()
    app = create_app(url, token="test")
    service = app.state.service
    original = service.start_turn("昨天的消息", str(uuid4()))
    service.finish_turn(original["id"], text="早上好")
    client = TestClient(app, headers={"Authorization": "Bearer test"})
    mid = original["id"] + "-assistant"
    assert client.patch("/v2/sessions/legacy/messages/" + mid, json={"favorite": True}).status_code == 200
    db = app.state.db
    with db.engine.begin() as connection:
        oid = connection.scalar(text("SELECT 'chat_messages'::regclass::oid"))
        connection.execute(text("DROP INDEX ix_chat_messages_timeline"))
        connection.execute(text("UPDATE schema_version SET version=3"))
        # The v3 projection returned text for every assistant turn.
        connection.execute(text("""
            CREATE OR REPLACE VIEW turn_message_projection AS
            SELECT id || '-assistant' AS msg_id, id AS turn_id, 'legacy'::text AS session_id,
                   'assistant'::text AS role, 'text'::text AS type, payload::jsonb->>'reply' AS content,
                   NULL::text AS media_ref, NULL::text AS asr_text, created_at, false AS favorite
            FROM records WHERE kind='turn'
        """))
    upgraded = Store(url)
    with upgraded.engine.connect() as connection:
        assert connection.scalar(text("SELECT 'chat_messages'::regclass::oid")) == oid
        assert connection.scalar(text("SELECT version FROM schema_version")) == CURRENT_VERSION
        assert connection.scalar(text("SELECT to_regclass('ix_chat_messages_timeline')"))
    assert client.get("/v2/sessions/legacy/messages").json()[1]["favorite"]
    new = service.start_turn("你能给我发语音吗", str(uuid4()))
    service.finish_turn(new["id"], text="你好", metadata={"reply_type": "audio", "reply_media_ref": "voice.wav"})
    assert client.get("/v2/sessions/legacy/messages").json()[-1]["media_ref"] == "voice.wav"


def test_system_voice_reads_supplied_words_as_text(monkeypatch):
    import sys
    from pathlib import Path
    from subprocess import CompletedProcess
    import pytest
    from fairy.voice import VoiceService

    if sys.platform != "darwin":
        pytest.skip("macOS system voice")
    monkeypatch.delenv("FAIRY_DATA_ROOT", raising=False)
    def synthesize(command, **options):
        assert options.get("input") == "-10 度".encode()
        Path(command[command.index("-o") + 1]).write_bytes(wav())
        return CompletedProcess(command, 0)
    monkeypatch.setattr("fairy.voice.subprocess.run", synthesize)
    assert VoiceService().speak("-10 度") == wav()


@pytest.mark.parametrize("recorded,tts_ready", [(False, True), (True, True), (True, False)])
def test_requested_spoken_answer_runs_normal_local_chat_and_replays(tmp_path, monkeypatch, recorded, tts_ready):
    import json
    import httpx

    monkeypatch.setenv("FAIRY_FILES_ROOT", str(tmp_path))
    monkeypatch.setenv("FAIRY_OLLAMA_MODEL", "test-local")
    question = "你能用语音给我做个自我介绍吗"
    answer = "你好，我叫 Fairy，很高兴认识你。"
    requests = []
    def local_model(request):
        assert request.url.path == "/api/chat"
        requests.append(json.loads(request.content)["messages"][-1]["content"])
        return httpx.Response(200, json={"done": True, "message": {"content": json.dumps({
            "reply_mode": "voice" if recorded else "text",
            "reply": answer, "outcome": "answered", "escalation_reason": "none", "memories": []
        })}})
    app = create_app(postgres_url(), token="test", transport=httpx.MockTransport(local_model))
    spoken = []
    # The mock synthesizer's availability must not depend on the host's /usr/bin/say.
    monkeypatch.setattr(app.state.voice, "status", lambda: {"local_tts": tts_ready, "local_asr": False})
    def speak(text):
        spoken.append(text)
        return wav()
    monkeypatch.setattr(app.state.voice, "speak", speak)
    c = TestClient(app, headers={"Authorization": "Bearer test", "Idempotency-Key": str(uuid4())})
    payload = {"text": question, "routing": "local_only"}
    if recorded:
        payload.update(text="做个自我介绍", media_type="audio", media_ref="question.wav", asr_text="做个自我介绍")
    first = c.post("/v2/turns", json=payload).json()
    retry = c.post("/v2/turns", json=payload).json()
    assert first["id"] == retry["id"]
    assert first["reply"] == answer
    assert len(requests) == 1
    assert "做个自我介绍" in requests[0]
    if not tts_ready:
        assert not spoken and "reply_media_ref" not in retry["model_route"]
        history = c.get("/v2/sessions/legacy/messages").json()
        assert [(m["type"], m["content"]) for m in history] == [("audio", payload["text"]), ("text", answer)]
        return
    assert spoken == [answer]
    assert c.get("/v2/files/content", params={"path": first["model_route"]["reply_media_ref"]}).content == wav()
    assert retry["model_route"]["reply_media_ref"] == first["model_route"]["reply_media_ref"]
    history = c.get("/v2/sessions/legacy/messages").json()
    assert [(m["type"], m["content"]) for m in history] == [("audio" if recorded else "text", payload["text"]), ("audio", answer)]


def test_requested_weather_voice_speaks_forecast_from_weather_tool(tmp_path, monkeypatch):
    import httpx
    from datetime import datetime
    from zoneinfo import ZoneInfo

    monkeypatch.setenv("FAIRY_FILES_ROOT", str(tmp_path))
    monkeypatch.setenv("FAIRY_SEARXNG_PORT", "8081")
    today = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
    def forecast(request):
        if request.url.host == "geocoding-api.open-meteo.com":
            return httpx.Response(200, json={"results": [{"name": "上海市", "feature_code": "PPLA",
                "latitude": 31.2, "longitude": 121.5, "timezone": "Asia/Shanghai"}]})
        assert request.url.host == "api.open-meteo.com"
        return httpx.Response(200, json={"timezone": "Asia/Shanghai", "daily": {"time": [today],
            "weather_code": [2], "temperature_2m_min": [6], "temperature_2m_max": [15]}})
    app = create_app(postgres_url(), token="test", transport=httpx.MockTransport(forecast))
    spoken = []
    def speak(text):
        spoken.append(text)
        return wav()
    monkeypatch.setattr(app.state.voice, "speak", speak)
    c = TestClient(app, headers={"Authorization": "Bearer test", "Idempotency-Key": str(uuid4())})
    question = "用语音告诉我上海今天的天气"
    response = c.post("/v2/turns", json={"text": question}).json()
    assert response["status"] == "completed"
    assert "多云" in response["reply"] and "15" in response["reply"]
    assert response["model_route"]["provider"] == "open-meteo"
    assert len(spoken) == 1 and "多云" in spoken[0] and "15摄氏度" in spoken[0]
    assert "https://" in response["reply"] and "https://" not in spoken[0]
    assert c.get("/v2/files/content", params={"path": response["model_route"]["reply_media_ref"]}).content == wav()


def test_voice_format_distinguishes_requested_answer_from_verbatim_speech():
    from fairy.chat_voice import voice_answer_question, voice_reply_text

    assert voice_answer_question("请用语音回答我：为什么天空是蓝色的？") == "为什么天空是蓝色的？"
    assert voice_answer_question("你能用语音给我做个自我介绍吗") == "做个自我介绍"
    assert voice_answer_question("给我发条语音讲个故事吧") == "讲个故事"
    for text in ("不要用语音给我做自我介绍", "怎么用语音做自我介绍", "用语音通话介绍一下自己", "用语音给小王讲故事"):
        assert voice_answer_question(text) is None
    assert voice_answer_question("用语音告诉我上海今天的天气") == "上海今天的天气"
    assert voice_reply_text("用语音回答我：为什么天空是蓝色的？") is None
    for text in ("不要用语音告诉我天气", "请用语音说：晚安", "他问：用语音告诉我天气", "你能用语音回答我吗？"):
        assert voice_answer_question(text) is None


def test_voice_render_timeout_and_oversize_preserve_the_complete_answer(tmp_path, monkeypatch):
    import asyncio
    import time
    from fairy import chat_voice

    class SlowVoice:
        def speak(self, text):
            time.sleep(0.03)
            return wav()
    monkeypatch.setattr(chat_voice, "VOICE_TIMEOUT_SECONDS", 0.005)
    for text, code in [("答复全文", "voice_timeout"), ("很长的回答" * 2200, "voice_too_long")]:
        reply, metadata = asyncio.run(chat_voice.render_voice_answer(text, str(uuid4()), SlowVoice(), tmp_path))
        assert reply == text and metadata == {"voice_error": code}
    assert not list(tmp_path.iterdir())


def test_audio_receipt_preserves_provider_and_cannot_revive_a_hidden_reply(tmp_path):
    from fairy.chat_voice import attach_voice_receipt

    app = create_app(postgres_url(), token="test")
    service = app.state.service
    first = service.start_turn("用语音告诉我天气", str(uuid4()))
    complete = service.finish_turn(first["id"], text="晴", metadata={"provider": "weather"})
    route = {"reply_type": "audio", "reply_media_ref": "weather.wav"}
    attached = attach_voice_receipt(service, complete, route)
    assert attached["model_route"] == {"provider": "weather", **route}
    assert attached["revision"] == complete["revision"] + 1
    stale = attach_voice_receipt(service, complete, {"voice_error": "voice_timeout"})
    assert stale["revision"] == attached["revision"] and stale["model_route"] == attached["model_route"]
    client = TestClient(app, headers={"Authorization": "Bearer test"})
    client.delete("/v2/sessions/legacy/messages/" + first["id"] + "-assistant").raise_for_status()
    hidden = attach_voice_receipt(service, attached, route)
    assert hidden["reply"] is None and "reply_media_ref" not in hidden["model_route"]
