"""Only synthesized media and a strict, offline Whisper stand-in are used here."""

import base64
import io
import shlex
import subprocess
import sys
import wave
from pathlib import Path

import pytest
from fairy.voice import TranscriptionInput, VoiceService
from fastapi import HTTPException


@pytest.fixture
def whisper(tmp_path, monkeypatch):
    model = tmp_path / "model.bin"
    model.touch()
    cli = tmp_path / "whisper-cli"
    # A shebang cannot encode a Python interpreter path containing spaces.
    cli.write_text(f"""#!/bin/sh
exec {shlex.quote(sys.executable)} - "$@" <<'PYTHON_STUB'
import sys
import wave
from pathlib import Path
source = Path(sys.argv[sys.argv.index('-f') + 1])
Path({str(tmp_path / "input-path")!r}).write_text(str(source))
with wave.open(str(source), 'rb') as audio:
    assert audio.getparams()[:3] == (1, 2, 16000)
    assert 0 < audio.getnframes() <= 16000 * 300
    assert len(audio.readframes(audio.getnframes())) == audio.getnframes() * 2
stamp = '' if '-nt' in sys.argv else '[00:00:00.000 --> 00:00:00.980] '
print(stamp + '预订周三下午的会议室。')
PYTHON_STUB
""")
    cli.chmod(0o700)
    monkeypatch.setenv("FAIRY_WHISPER_MODEL", str(model))
    monkeypatch.setenv("FAIRY_WHISPER_CLI", str(cli))
    monkeypatch.delenv("FAIRY_DATA_ROOT", raising=False)
    return tmp_path / "input-path"


def wav_bytes(rate=16000, seconds=1, channels=1):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setparams((channels, 2, rate, 0, "NONE", ""))
        wav.writeframes(b"\x10\x0f\xf0\xf0" * (rate * seconds * channels // 2))
    return buffer.getvalue()


def transcribe(data, mime):
    return VoiceService().transcribe(
        TranscriptionInput(
            audio_base64=base64.b64encode(data).decode(),
            media_type=mime,
        )
    )


@pytest.fixture
def m4a(tmp_path):
    wav = tmp_path / "input.wav"
    wav.write_bytes(wav_bytes())
    encoded = tmp_path / "recording.m4a"
    subprocess.run(
        ["/usr/bin/afconvert", "-f", "m4af", "-d", "aac", str(wav), str(encoded)], check=True
    )
    return encoded.read_bytes()


@pytest.mark.skipif(sys.platform != "darwin", reason="Core Audio")
def test_iphone_aac_is_decoded_before_local_whisper(whisper, m4a):
    assert transcribe(m4a, "audio/mp4; codecs=mp4a.40.2") == {
        "text": "预订周三下午的会议室。",
        "provider": "local_whisper",
        "language": "zh",
        "cloud_used": False,
        "audio_persisted": False,
    }
    assert not Path(whisper.read_text()).parent.exists()


@pytest.mark.skipif(sys.platform != "darwin", reason="Core Audio")
def test_resamples_stereo_wave_for_whisper(whisper):
    assert "周三" in transcribe(wav_bytes(44100, channels=2), "audio/wav")["text"]


def test_rejects_overlong_pcm_before_whisper(whisper):
    with pytest.raises(HTTPException) as error:
        transcribe(wav_bytes(8000, seconds=301), "audio/wav")
    assert error.value.status_code == 413
    assert not whisper.exists()


def test_audio_import_uses_timestamps_and_file_provenance(tmp_path, whisper):
    from fairy.mobile_attachments import attachment_context, direct_attachment_reply

    name = "录音.WAV"
    path = tmp_path / name
    path.write_bytes(wav_bytes())
    result = attachment_context(tmp_path, name, "file", name, source_id="turn")
    assert result.get("format") == "audio"
    assert "00:00" in result["excerpt"] and "周三" in result["excerpt"]
    assert "周三" in direct_attachment_reply(name, result)
    assert direct_attachment_reply("那是周几？", result) is None
    digest = result["_source_route"]["attachment_sha256"]
    path.write_bytes(b"changed")
    assert (
        "已变更"
        in attachment_context(
            tmp_path,
            name,
            "file",
            source_id="turn",
            expected_digest=digest,
        )["unavailable"]
    )


def test_oversized_media_is_never_decoded(tmp_path, whisper):
    from fairy.mobile_attachments import attachment_context

    with (tmp_path / "huge.mov").open("wb") as file:
        file.truncate(64 * 1024 * 1024 + 1)
    result = attachment_context(tmp_path, "huge.mov", "video")
    assert "64" in result["status"] and "分段" in result["status"]
    assert not whisper.exists()


def test_audio_import_errors_are_explicit(tmp_path, whisper, monkeypatch):
    from fairy.mobile_attachments import attachment_context

    (tmp_path / "long.wav").write_bytes(wav_bytes(8000, seconds=301))
    assert "5 分钟" in attachment_context(tmp_path, "long.wav", "file")["status"]
    monkeypatch.delenv("FAIRY_WHISPER_MODEL")
    assert "未配置" in attachment_context(tmp_path, "long.wav", "file")["status"]
    assert not whisper.exists()


def test_recent_video_reference_survives_intervening_document(owner_app, tmp_path, monkeypatch):
    from fairy import mobile_attachments as attachments

    app, _ = owner_app
    service = app.state.service
    for name, media in [("第一段.mov", "video"), ("新片.mp4", "file"), ("事项.txt", "file")]:
        (tmp_path / name).write_bytes(b"test")
        turn = service.start_turn(name, name, media_type=media, media_ref=name)
        service.finish_turn(turn["id"], text="收到")

    def ask(question):
        r = service.start_turn(question, question)
        result = attachments.turn_attachment(app.state.db, tmp_path, question, r, {}, True)
        service.finish_turn(r["id"], text="答复", metadata=(result or {}).get("_source_route"))
        return result

    monkeypatch.setattr(
        attachments,
        "extract_media",
        lambda *a, **kw: {"format": "video", "excerpt": "内容"},
        raising=False,
    )
    assert (ask("刚才的视频里说了什么？") or {}).get("name") == "新片.mp4"
    assert ask("总结 第一段.mov")["name"] == "第一段.mov"
    assert ask("第 10 秒的画面呢？")["name"] == "第一段.mov"
    assert ask("明天吃什么好？") is None
    assert ask("当时说了什么？") is None
    assert ask("怎么剪辑视频？") is None


@pytest.fixture
def movie(tmp_path):
    import os
    import shutil

    ffmpeg = os.environ.get("FAIRY_FFMPEG") or shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg unavailable")
    path = tmp_path / "sample.mp4"
    subprocess.run(
        [
            ffmpeg,
            "-nostdin",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=480x320:duration=4",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=550:duration=4",
            "-c:v",
            "mpeg4",
            "-c:a",
            "aac",
            str(path),
        ],
        check=True,
        timeout=12,
    )
    return path


@pytest.mark.parametrize("upload", ["file", "video"])
def test_real_video_decode_and_timed_ocr(movie, whisper, upload, monkeypatch):
    from fairy import media_extract
    from fairy.mobile_attachments import attachment_context

    def ocr(frame, suffix, *, timeout):
        assert 0 < timeout <= 32
        assert frame.startswith(b"\xff\xd8") and suffix == ".jpg"
        return {"text": "季度计划"}

    monkeypatch.setattr(media_extract, "extract_image", ocr)
    result = attachment_context(movie.parent, movie.name, upload, "第 2 秒的画面")
    assert result.get("format") == "video"
    assert "周三" in result["excerpt"] and "季度计划" in result["excerpt"]
    assert "00:02" in result["excerpt"]
    assert base64.b64decode(result["image"]).startswith(b"\xff\xd8")
    assert "image" not in media_extract.extract_media(movie.read_bytes(), ".mp4")
    assert not Path(whisper.read_text()).parent.exists()


def test_missing_whisper_leaves_video_evidence_available(movie, monkeypatch):
    from fairy import media_extract

    monkeypatch.delenv("FAIRY_WHISPER_MODEL", raising=False)
    monkeypatch.setattr(media_extract, "extract_image", lambda *args, **kwargs: {"text": "立项"})
    result = media_extract.extract_media(movie.read_bytes(), ".mov")
    assert "立项" in result["overview"] and "未配置" in result["overview"]
    assert "抽帧" in result["excerpt"] and "部分" in result["excerpt"]


def test_video_does_not_accept_a_playlist(tmp_path, whisper):
    from fairy.mobile_attachments import attachment_context

    (tmp_path / "list.mov").write_bytes(b"#EXTM3U\n#EXTINF:5\nfile:///secret")
    result = attachment_context(tmp_path, "list.mov", "file")
    assert "无法" in result["status"] and "secret" not in str(result)
    assert not whisper.exists()


def test_import_ogg_cannot_exceed_duration_limit(whisper, monkeypatch):
    from fairy import media_extract

    # Imported .ogg must be decoded and checked, never passed straight to Whisper.
    monkeypatch.setattr(media_extract, "_ffmpeg", lambda: None)
    response = media_extract.extract_media(b"not an Ogg file", ".ogg")
    assert "无法" in response["status"]
    assert not whisper.exists()


def test_matroska_audio_and_text(movie, whisper, monkeypatch):
    from fairy import media_extract

    monkeypatch.setattr(media_extract, "extract_image", lambda *args, **kwargs: {"text": "立项"})
    target = movie.with_suffix(".mkv")
    subprocess.run(
        [media_extract._ffmpeg(), "-v", "error", "-i", str(movie), "-c", "copy", str(target)],
        check=True,
        timeout=10,
    )
    result = media_extract.extract_media(target.read_bytes(), ".mkv")
    assert "立项" in result.get("excerpt", "") and "周三" in result["excerpt"]


def test_video_turn_sends_private_image_to_local_model_and_honors_withdrawal(tmp_path, monkeypatch):
    import json
    from uuid import uuid4

    import httpx
    from fairy import mobile_attachments
    from fairy.app import create_app
    from fastapi.testclient import TestClient

    from tests.db import postgres_url

    monkeypatch.setenv("FAIRY_FILES_ROOT", str(tmp_path / "files"))
    monkeypatch.setenv("FAIRY_OLLAMA_MODEL", "test-local")
    monkeypatch.setenv("FAIRY_CAMERA_MODEL", "test-local-vision")
    monkeypatch.setattr(
        mobile_attachments,
        "extract_media",
        lambda *args, **kw: {
            "format": "video",
            "image": "YWJj",
            "excerpt": "画面文字是秋天",
            "overview": "抽帧内容",
        },
    )
    prompts = []

    def local(req):
        assert req.url.path == "/api/chat"
        data = json.loads(req.content)
        prompts.append(data)
        return httpx.Response(
            200,
            json={
                "done": True,
                "message": {
                    "content": json.dumps(
                        {
                            "reply": "第 3 秒出现了秋天",
                            "outcome": "answered",
                            "escalation_reason": "none",
                            "memories": [],
                        }
                    )
                },
            },
        )

    app = create_app(postgres_url(), token="owner", transport=httpx.MockTransport(local))
    client = TestClient(app, headers={"Authorization": "Bearer owner"})
    params = {"path": "movie.mov"}
    client.put("/v2/files/content", params=params, content=b"movie").raise_for_status()

    def send(question, **metadata):
        return (
            client.post(
                "/v2/turns",
                json={"text": question, "routing": "cloud_assist", **metadata},
                headers={"Idempotency-Key": str(uuid4())},
            )
            .raise_for_status()
            .json()
        )

    first = send("movie.mov", media_type="video", media_ref="movie.mov")
    assert first["status"] == "completed" and prompts
    for question in ("第 3 秒画面是什么？", "刚才的视频里讲了什么？"):
        followup = send(question)
        assert followup["model_route"]["attachment_source_turn_id"] == first["id"]
        assert not followup["model_route"]["cloud_used"]
        assert prompts[-1]["model"] == "test-local-vision"
        assert prompts[-1]["messages"][-1]["images"] == ["YWJj"]
        assert "秋天" in prompts[-1]["messages"][1]["content"]
    client.delete("/v2/files/item", params=params).raise_for_status()
    client.put("/v2/files/content", params=params, content=b"movie").raise_for_status()
    assert "来源不可用" in send("请分析 movie.mov")["reply"]
    assert len(prompts) == 3


def test_frame_ocr_has_a_bounded_cold_start_and_passes_no_credentials(tmp_path, monkeypatch):
    import os

    from fairy import document_extract

    monkeypatch.setattr(document_extract.sys, "platform", "darwin")
    monkeypatch.setattr(document_extract, "mac_bridge_helper", lambda: tmp_path / "bridge")
    monkeypatch.setenv("FAIRY_CLOUD_API_KEY", "secret-must-stay-in-process")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("TMPDIR", str(tmp_path))

    def recognize(args, **kwargs):
        assert kwargs["env"] == {"PATH": os.defpath}
        assert kwargs["timeout"] == 32
        return subprocess.CompletedProcess(args, 0, '{"lines":[{"text":"会议"}]}')

    monkeypatch.setattr(document_extract.subprocess, "run", recognize)
    assert document_extract.extract_image(b"test", ".jpg", timeout=32)["text"] == "会议"


def test_video_timeline_exceeding_limit_is_rejected_before_ocr(tmp_path, whisper, monkeypatch):
    from fairy import media_extract

    ffmpeg = media_extract._ffmpeg()
    if not ffmpeg:
        pytest.skip("FFmpeg unavailable")
    movie = tmp_path / "long.mp4"
    subprocess.run(
        [
            ffmpeg,
            "-nostdin",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=blue:size=32x24:rate=1:duration=302",
            "-c:v",
            "mpeg4",
            str(movie),
        ],
        check=True,
        timeout=12,
    )
    monkeypatch.setattr(media_extract, "extract_image", lambda *a, **kw: pytest.fail("Unexpected OCR"))
    assert "5 分钟" in media_extract.extract_media(movie.read_bytes(), ".mp4")["status"]
    assert not whisper.exists()


@pytest.mark.skipif(sys.platform != "darwin", reason="Core Audio")
def test_highly_compressed_long_recording_is_bounded_before_whisper(tmp_path, whisper):
    raw = tmp_path / "long.wav"
    raw.write_bytes(wav_bytes(16000, seconds=305))
    compressed = tmp_path / "long.m4a"
    subprocess.run(
        ["/usr/bin/afconvert", "-f", "m4af", "-d", "aac", str(raw), str(compressed)],
        check=True,
        timeout=15,
    )
    with pytest.raises(HTTPException) as exc:
        transcribe(compressed.read_bytes(), "audio/x-m4a")
    assert exc.value.status_code == 413
    assert not whisper.exists()
