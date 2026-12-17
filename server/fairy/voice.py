"""Local-only speech adapters; audio remains in temporary files and is never persisted."""

from __future__ import annotations

import io
import wave
import atexit
import socket
import struct
import threading
import base64
import binascii
import os
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from .service import fail
from .speech_text import bounded_phrases
from .mlx_speech import BREEZE_PROFILE, read_exact, voice_paths


MAX_AUDIO_SECONDS = 300
MAX_WAVE_BYTES = 16000 * 2 * MAX_AUDIO_SECONDS + 65536


def _mono_wave(path):
    try:
        with wave.open(str(path), "rb") as stream:
            frames = stream.getnframes()
            if frames > MAX_AUDIO_SECONDS * stream.getframerate():
                fail(413, "audio_too_long")
            if not frames or stream.getparams()[:3] != (1, 2, 16000):
                return False
            stream.setpos(frames - 1)
            return len(stream.readframes(1)) == 2
    except (EOFError, OSError, ValueError, wave.Error, struct.error):
        return False


def _normalize_audio(source, directory):
    if source.suffix == ".wav" and _mono_wave(source):
        return source
    if sys.platform != "darwin" or source.suffix in (".webm", ".ogg"):
        # Preserve CLI-native formats on other hosts and existing browser recordings.
        return source
    output = Path(directory) / "mono.wav"
    # Set the file-size limit in a fresh child, never in the threaded API process.
    # A short compressed upload may expand to hours of PCM.
    run_limited = (
        "import os, resource, signal, sys; "
        "signal.signal(signal.SIGXFSZ, signal.SIG_DFL); "
        "n = int(sys.argv[1]); resource.setrlimit(resource.RLIMIT_FSIZE, (n,n)); "
        "os.execv(sys.argv[2], sys.argv[2:])"
    )
    try:
        result = subprocess.run(
            [sys.executable, "-I", "-S", "-c", run_limited, str(MAX_WAVE_BYTES),
             "/usr/bin/afconvert", "-f", "WAVE", "-d", "LEI16@16000", "-c", "1",
             "--mix", str(source), str(output)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env={"PATH": os.defpath}, timeout=20, check=False,
        )
        size = output.stat().st_size if output.is_file() else 0
        if result.returncode == -signal.SIGXFSZ or size >= MAX_WAVE_BYTES:
            fail(413, "audio_too_long")
        if result.returncode != 0 or not _mono_wave(output):
            fail(422, "local_audio_decode_failed")
    except (OSError, subprocess.TimeoutExpired):
        fail(503, "local_audio_decode_failed")
    return output


class SpeechInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=8000)


class TranscriptionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    audio_base64: str = Field(min_length=1, max_length=14_000_000)
    media_type: str = Field(default="audio/webm", max_length=100)
    language: str = Field(default="zh", pattern=r"^[a-zA-Z-]{2,12}$")


class LiveInput(TranscriptionInput):
    """Server-generated PCM wave; no on-disk recording for live calls."""


class VoiceService:
    def __init__(self):
        self._lock = threading.Lock()
        self._chat_greeting_lock = threading.Lock()
        self._chat_greeting = None
        self._child = None
        self._stream = None
        data_root = os.getenv("FAIRY_DATA_ROOT")
        self.root = Path(data_root) if data_root else None
        selector = self.root / "identity/voice/active-profile" if self.root else None
        self.selected_profile = bool(selector and selector.is_file())
        self.profile = selector.read_text().strip() if self.selected_profile else "qwen"
        if self.root:
            self.model_path, self.reference = voice_paths(self.root, self.profile)

    def _configured(self):
        return self.root is not None and (self.selected_profile or self.reference.exists() or self.reference.with_suffix(".txt").is_file())

    def _ready(self):
        return self._configured() and all(path.is_file() for path in (
            self.reference, self.reference.with_suffix(".txt"), self.model_path / "config.json",
            self.model_path / "model.safetensors", self.root / "models/mlx-env/bin/python",
        ))

    def close(self):
        if self._stream:
            self._stream.close()
            self._stream = None
        if self._child:
            if self._child.poll() is None:
                try:
                    self._child.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self._child.terminate()
                    try:
                        self._child.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        self._child.kill()
            self._child.wait()
            self._child = None
        atexit.unregister(self.close)

    def _fairy_speech(self, text):
        if not self._ready():
            fail(503, "fairy_voice_assets_unavailable")
        if not self._lock.acquire(timeout=30):
            fail(503, "fairy_voice_busy")
        try:
            if self._child is None or self._child.poll() is not None:
                self.close()
                parent, child = socket.socketpair()
                self._stream = parent
                parent.settimeout(120)
                with child:
                    self._child = subprocess.Popen(
                        [self.root / "models/mlx-env/bin/python", Path(__file__).with_name("mlx_speech.py"),
                         str(child.fileno()), str(self.root), self.profile], pass_fds=(child.fileno(),),
                        env={**{k: os.environ[k] for k in ("HOME", "TMPDIR", "PATH", "LANG") if k in os.environ},
                             "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"},
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    )
                atexit.register(self.close)
            pieces = []
            # Bound each model utterance. Fail the whole request if any piece is missing.
            for phrase in bounded_phrases(text, 180):
                data = phrase.encode()
                self._stream.sendall(struct.pack("!I",len(data)) + data)
                size, = struct.unpack("!I",read_exact(self._stream, 4))
                if not 44 < size <= 8_000_000:
                    raise ValueError("invalid_audio")
                with wave.open(io.BytesIO(read_exact(self._stream, size))) as chunk:
                    pieces.append(chunk.readframes(chunk.getnframes()))
                if sum(map(len,pieces)) + 44 > 8_000_000:
                    raise ValueError("audio_too_large")
            result = io.BytesIO()
            with wave.open(result,"wb") as out:
                out.setparams((1,2,22050,0,"NONE",""))
                out.writeframes(b"".join(pieces))
            return result.getvalue()
        except (EOFError, OSError, ValueError, wave.Error):
            self.close()
            fail(503, "fairy_voice_generation_failed")
        finally:
            self._lock.release()

    @staticmethod
    def whisper_cli():
        configured = os.getenv("FAIRY_WHISPER_CLI", "").strip()
        candidates = [
            configured,
            shutil.which("whisper-cli") or "",
            "/opt/homebrew/bin/whisper-cli",
            "/usr/local/bin/whisper-cli",
        ]
        return next(
            (Path(value) for value in candidates if value and Path(value).is_file()),
            Path(""),
        )

    def status(self):
        whisper = self.whisper_cli()
        model = Path(os.getenv("FAIRY_WHISPER_MODEL", ""))
        say = Path("/usr/bin/say")
        return {
            "local_tts": self._ready() if self._configured() else sys.platform == "darwin" and say.is_file(),
            "tts_provider": ("fairy_breeze2_reference" if self.profile == BREEZE_PROFILE else
                             "fairy_qwen3_reference" if self._configured() else "system_say"),
            "tts_name": ("Fairy 年轻女声·连贯降噪版" if self.profile == BREEZE_PROFILE else
                         "Fairy 专属音色" if self._configured() else "系统音色"),
            "local_asr": whisper.is_file() and model.is_file(),
            "whisper_cli_configured": whisper.is_file(),
            "whisper_model_configured": model.is_file(),
            "audio_persisted": False,
            "cloud_used": False,
        }

    def chat_greeting(self, text, encode):
        # Only the built-in greeting is retained, scoped to this voice backend.
        with self._chat_greeting_lock:
            if self._chat_greeting is None or self._chat_greeting[0] != text:
                self._chat_greeting = (text, encode(self.speak(text)))
            return self._chat_greeting[1]

    def warm_up(self):
        if self._ready():
            self.speak("你好。")

    def speak(self, text):
        if self._configured():
            return self._fairy_speech(text)
        say = Path("/usr/bin/say")
        if sys.platform != "darwin" or not say.is_file():
            fail(503, "local_tts_unavailable")
        with tempfile.TemporaryDirectory(prefix="fairy-tts-") as directory:
            output = Path(directory) / "speech.wav"
            try:
                process = subprocess.run(
                    [
                        str(say),
                        "-o",
                        str(output),
                        "--file-format=WAVE",
                        "--data-format=LEI16@22050",
                    ],
                    input=text.encode("utf-8"),
                    capture_output=True,
                    timeout=30,
                    check=False,
                    env={"PATH": os.defpath},
                )
            except (OSError, subprocess.TimeoutExpired):
                fail(503, "local_tts_failed")
            if process.returncode != 0 or not output.is_file():
                fail(503, "local_tts_failed")
            audio = output.read_bytes()
            if len(audio) > 8_000_000 or not audio.startswith(b"RIFF"):
                fail(503, "local_tts_invalid_output")
            return audio

    def _decode_live(self, wav, *, alternate=False, prompt=None):
        model = os.getenv("FAIRY_WHISPER_MODEL", "")
        cli = self.whisper_cli()
        if not cli.is_file() or not Path(model).is_file():
            fail(503, "local_asr_not_configured")
        strategy = ["-bs", "1", "-bo", "1", "-nf"] if alternate else []
        if alternate and prompt:
            from pypinyin.phrases_dict import phrases_dict
            if len(prompt) == 2 and prompt in phrases_dict:
                strategy.extend(["--prompt", prompt])
        try:
            process = subprocess.run(
                # For stdin, whisper.cpp can inherit "-" as its output basename
                # and suppress the segment callback. Set a distinct basename,
                # leaving all file writers off so only stdout receives the text.
                [str(cli), "-m", model, "-l", "zh", "-nt", "-np", "-of", os.devnull, *strategy, "-"],
                input=wav, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                timeout=1.5 if alternate else 30, check=False, env={"PATH": os.defpath},
            )
        except (OSError, subprocess.TimeoutExpired):
            fail(503, "local_asr_failed")
        if process.returncode:
            fail(503, "local_asr_failed")
        return process.stdout.decode("utf-8", "replace").strip()[:2048]

    def alternative(self, wav, *, prompt=None):
        """One bounded greedy pass; output is never parsed as an instruction."""
        return self._decode_live(wav, alternate=True, prompt=prompt)

    def transcribe(self, body):
        status = self.status()
        if not status["local_asr"]:
            fail(503, "local_asr_not_configured")
        suffix = {
            "audio/webm": ".webm",
            "audio/ogg": ".ogg",
            "audio/wav": ".wav",
            "audio/x-wav": ".wav",
            "audio/mp4": ".m4a",
            "audio/m4a": ".m4a",
            "audio/x-m4a": ".m4a",
            "audio/aac": ".aac",
            "audio/mpeg": ".mp3",
            "audio/mp3": ".mp3",
        }.get(body.media_type.split(";", 1)[0].strip().casefold())
        if not suffix:
            fail(415, "unsupported_audio_type")
        try:
            audio = base64.b64decode(body.audio_base64, validate=True)
        except (ValueError, binascii.Error):
            fail(422, "invalid_audio_base64")
        if not audio or len(audio) > 10_000_000:
            fail(413, "audio_too_large")
        if isinstance(body, LiveInput):
            text = self._decode_live(audio)
            return dict(text=text, language="zh", provider="local_whisper", cloud_used=False, audio_persisted=False)
        with tempfile.TemporaryDirectory(prefix="fairy-asr-") as directory:
            source = Path(directory) / ("input" + suffix)
            source.write_bytes(audio)
            text = self.transcribe_file(source, body.language, timestamps=False)
        return {
            "text": text,
            "language": body.language,
            "provider": "local_whisper",
            "audio_persisted": False,
            "cloud_used": False,
        }

    def transcribe_file(self, source, language="auto", *, timestamps=True):
        """Transcribe a bounded private copy. Preserve Whisper time ranges for file questions."""
        whisper = self.whisper_cli()
        model = Path(os.getenv("FAIRY_WHISPER_MODEL", ""))
        if not whisper.is_file() or not model.is_file():
            fail(503, "local_asr_not_configured")
        with tempfile.TemporaryDirectory(prefix="fairy-pcm-") as directory:
            path = _normalize_audio(source, directory)
            try:
                process = subprocess.run(
                    [str(whisper), "-m", str(model), "-f", str(path), "-l", language,
                     *([] if timestamps else ["-nt"]), "-np"],
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    text=True, encoding="utf-8", errors="replace",
                    timeout=120, check=False, env={"PATH": os.defpath},
                )
            except (OSError, subprocess.TimeoutExpired):
                fail(503, "local_asr_failed")
            if process.returncode != 0:
                fail(503, "local_asr_failed")
            text = process.stdout.strip()
            if not text:
                fail(422, "local_asr_no_speech")
            return text[:16000]
