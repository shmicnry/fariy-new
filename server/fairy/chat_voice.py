"""Explicit voice replies in the owner's chat, synthesized with the selected local voice."""
import asyncio
import fcntl
import io
import json
import os
import re
import secrets
import subprocess
import tempfile
import wave
from pathlib import Path
from uuid import UUID

from fastapi import HTTPException

from .mobile_files import directory
from .store import view
from .speech_text import spoken_answer

_REQUEST = re.compile(
    r"(?:Fairy[，,\s]*)?(?:你)?(?:可不可以|能不能|可以|能|请)?(?:给我|帮我)?"
    r"(?:发(?:给我)?(?:一?[条段个])?语音(?:消息)?(?:给我)?|用语音(?:回[复答]我?|说))",
    re.IGNORECASE,
)
_ANSWER = re.compile(
    r"(?:Fairy[，,\s]*)?(?:你)?(?:可不可以|能不能|可以|能|请)?(?:帮我)?"
    r"用语音(?:回答我?|回复我?|告诉我)[，,：:\s]*",
    re.IGNORECASE | re.DOTALL,
)
# A request for original content, as distinct from reading supplied words aloud.
_VOICE_TASK = re.compile(
    r"(?:Fairy[，,\s]*)?(?:请)?(?:你)?(?:可不可以|能不能|可以|能|帮我)?(?:给我|帮我)?"
    r"(?:用语音(?:消息)?|发(?:给我)?(?:一?[条段个])?语音(?:消息)?)[，,\s]*(?:给我|为我|帮我)?"
    r"(?P<task>(?:做(?:一?个)?自我介绍|自我介绍|介绍|讲|解释|总结|推荐|聊聊|说说|分析|描述).*?)"
    r"(?:吗|么|吧)?[？?。！!]*", re.IGNORECASE | re.DOTALL,
)
VOICE_TIMEOUT_SECONDS = 90
_GREETING = "你好，我是 Fairy。我在听。"


def voice_answer_question(text):
    text = text.strip()
    match = _ANSWER.match(text)
    if not match:
        task = _VOICE_TASK.fullmatch(text)
        return task["task"].strip() if task else None
    question = text[match.end():].strip()
    if not question or re.fullmatch(r"(?:吗|么|吧|好吗|可以吗)?[，,：:\s。？！?!]*", question):
        return None
    return question


def voice_reply_text(text):
    text = text.strip()
    if voice_answer_question(text) is not None:
        return None
    match = _REQUEST.match(text)
    if not match:
        return None
    tail = text[match.end():].strip()
    if re.fullmatch(r"[，,\s]*(?:来?听(?:一下|一听|听)?)?(?:吗|嘛|么|吧|好吗|可以吗)?[？?。！!]*", tail):
        return _GREETING
    # Only speak supplied words after an explicit content marker.
    if match.group().endswith("用语音说"):
        words = tail.lstrip("：: ").strip()
    else:
        content = re.fullmatch(r"[，,\s]*(?:内容是|说一下|就说|说|[：:])[：:\s]*(.+)", tail, re.DOTALL)
        words = content.group(1).strip() if content else ""
    return words or None


def compact_voice(audio):
    if len(audio) > 8_000_000:
        raise ValueError("oversized_voice")
    with wave.open(io.BytesIO(audio)) as wav:
        frames = wav.getnframes()
        if frames < 1 or len(wav.readframes(frames)) != frames * wav.getnchannels() * wav.getsampwidth():
            raise ValueError("incomplete_voice")
    converter = Path("/usr/bin/afconvert")
    if len(audio) >= 16_384 and converter.is_file():
        try:
            with tempfile.TemporaryDirectory(prefix="fairy-chat-voice-") as folder:
                source = Path(folder) / "speech.wav"
                encoded = source.with_suffix(".m4a")
                source.write_bytes(audio)
                subprocess.run([str(converter), "-f", "m4af", "-d", "aac", "-b", "32000", str(source), str(encoded)],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=3)
                compact = encoded.read_bytes()
                if compact[4:8] == b"ftyp" and len(compact) < len(audio):
                    return ".m4a", compact
        except (OSError, subprocess.SubprocessError):
            pass
    return ".wav", audio


def _publish(file_root, name, audio):
    with directory(file_root, []) as fd:
        staged = ".voice-" + secrets.token_hex(16)
        handle = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=fd)
        try:
            with os.fdopen(handle, "wb") as output:
                output.write(audio)
            fcntl.flock(fd, fcntl.LOCK_EX)
            os.link(staged, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
        finally:
            os.unlink(staged, dir_fd=fd)


def discard_chat_voice(file_root, media_ref):
    if not re.fullmatch(r"Fairy-语音-[a-f0-9-]{36}\.(?:wav|m4a)", media_ref):
        return
    with directory(file_root, []) as fd:
        try:
            os.unlink(media_ref, dir_fd=fd)
        except FileNotFoundError:
            pass


async def render_voice_answer(answer, turn_id, voice, file_root, *, verbatim=False):
    if len(answer) > 8000:
        return answer, {"voice_error": "voice_too_long"}
    words = answer if verbatim else spoken_answer(answer)
    try:
        async with asyncio.timeout(VOICE_TIMEOUT_SECONDS):
            if words == _GREETING:
                extension, audio = await asyncio.to_thread(voice.chat_greeting, words, compact_voice)
            else:
                extension, audio = await asyncio.to_thread(lambda: compact_voice(voice.speak(words)))
        name = f"Fairy-语音-{UUID(turn_id)}{extension}"
        # A late result after timeout or cancellation must never publish a file.
        _publish(file_root, name, audio)
    except TimeoutError:
        return answer, {"voice_error": "voice_timeout"}
    except (HTTPException, OSError, ValueError, wave.Error, EOFError):
        return answer, {"voice_error": "voice_unavailable"}
    return answer, {"reply_type": "audio", "reply_media_ref": name}


def attach_voice_receipt(service, finished, route):
    """Attach audio only while the committed version of the answer is still visible."""
    with service.db.tx() as session:
        row = service.get(session, finished["id"], "turn")
        current = view(row)
        if row.status != "completed" or row.revision != finished["revision"] or not current.get("reply"):
            return current
        data = json.loads(row.payload)
        data["model_route"] = {**(data.get("model_route") or {}), **route}
        row.payload = json.dumps(data, ensure_ascii=False)
        row.revision += 1
        return view(row)


async def chat_voice_reply(text, turn_id, voice, file_root, preview=None):
    words = voice_reply_text(text)
    if words is None:
        return None
    if preview:
        await preview(words)
    return await render_voice_answer(words, turn_id, voice, file_root, verbatim=True)
