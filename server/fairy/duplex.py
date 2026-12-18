"""Full-duplex voice runtime.

Absorbs two ideas from Realtime-Venus' Harness runtime:
  * completion is not delivery — background work is only DELIVERED after the
    originating session actually played the result (playback ack required);
  * short bursts while the assistant speaks are backchannels, real speech
    (>=500ms) is a barge-in that stops playback immediately.

Audio path: client sends PCM16LE mono 16k frames over WebSocket; an energy VAD
segments utterances; local whisper transcribes; the shared turn pipeline
answers; local TTS speaks sentence chunks that the client acknowledges.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import logging
import math
import re
import sys
import time
import wave
from array import array
from collections import deque
from uuid import uuid4

from fastapi import HTTPException, WebSocket
from pydantic import ValidationError

from . import expression as feedback_text
from . import performance, awareness, chat_capabilities, initiative, live_senses, live_priority
from . import language_dialogue as language, language_profile, read_tools
from .understanding import spoken_city as _spoken_city, weather_request as _weather_request
from .call_intents import call_fact, call_intent, call_phrase
from .chat_voice import compact_voice
from .device_location import DeviceLocation, asks_local_weather, location_answer, status_answer
from .service import fail
from .store import now, view
from .speech_text import bounded_phrases, split_sentences, spoken_answer
from .voice import LiveInput

FRAME_BYTES = 640  # 20ms of PCM16LE mono @16kHz
LOG = logging.getLogger("uvicorn.error")
CALL_FOLLOWUP_IDLE_SECONDS = 18
HANGUP_PROBE_INTERVAL = 1.25
FAREWELL_TIMEOUT = 2.5
WEATHER_FOLLOWUP_SECONDS = 120

def _final_asr(result):
    return not (result.get("partial") or result.get("is_partial") or result.get("final", True) is not True
                or result.get("is_final", True) is not True)


def _local_asr(result):
    return result.get("provider", "local_whisper") == "local_whisper" and result.get("cloud_used", False) is False


def valid_camera_jpeg(image):
    if not isinstance(image, str) or not 0 < len(image) <= 400_000:
        return False
    try:
        raw = base64.b64decode(image, validate=True)
    except ValueError:
        return False
    return raw.startswith(b"\xff\xd8\xff") and raw.endswith(b"\xff\xd9")


class EnergyVad:
    """Tiny energy VAD: adaptive noise floor, 40ms onset and owner-adjusted offset."""

    def __init__(self) -> None:
        self.noise_floor = 120.0
        self.in_speech = False
        self.speech_ms = 0
        self.voiced_ms = 0
        self.endpoint_ms = 600
        self.longest_pause_ms = 0
        self._gap_ms = 0
        self.continuation_ms = None
        self.silence_ms = 0
        self._voiced_run = 0
        self._until_quiet = 0
        self._continued = False
        self._buf = bytearray()

    def push(self, pcm: bytes) -> list[dict]:
        self._buf.extend(pcm)
        events: list[dict] = []
        while len(self._buf) >= FRAME_BYTES:
            frame = bytes(self._buf[:FRAME_BYTES])
            del self._buf[:FRAME_BYTES]
            samples = array("h", frame)
            if sys.byteorder == "big":
                samples.byteswap()
            rms = int(math.sqrt(sum(s * s for s in samples) / len(samples)))
            threshold = max(250.0, self.noise_floor * 3)
            voiced = rms >= threshold
            if self._until_quiet:
                self._until_quiet = 600 if voiced else max(0, self._until_quiet - 20)
            if not voiced:
                self.noise_floor = 0.95 * self.noise_floor + 0.05 * rms
            if not self.in_speech:
                if not voiced and self._gap_ms:
                    self._gap_ms = self._gap_ms + 20 if self._gap_ms < 1000 else 0
                self._voiced_run = self._voiced_run + 1 if voiced else 0
                if self._voiced_run >= 2:
                    self.continuation_ms = self._gap_ms or None
                    self._gap_ms = 0
                    self._continued = bool(self._until_quiet)
                    self.in_speech = True
                    self.longest_pause_ms = 0
                    self.speech_ms = 40
                    self.voiced_ms = 40
                    self.silence_ms = 0
                    events.append({"event": "speech_start", "duration_ms": 40})
            else:
                self.speech_ms += 20
                if voiced:
                    self.longest_pause_ms = max(self.longest_pause_ms, self.silence_ms)
                    self.voiced_ms += 20
                    self.silence_ms = 0
                else:
                    self.silence_ms += 20
                # Keep a minimum quiet boundary for a short command and preserve
                # the existing independent truncation rule for long audio.
                offset = 600 if self.voiced_ms < 500 else self.endpoint_ms
                if self.silence_ms >= offset or self.speech_ms >= 30000:
                    kind = "speech_end" if self.voiced_ms >= 250 else "speech_discarded"
                    events.append({"event": kind, "duration_ms": self.speech_ms, "voiced_ms": self.voiced_ms})
                    # The ASR budget can split one utterance in two. Neither side
                    # is an independently spoken desktop instruction.
                    if self.speech_ms >= 30000:
                        self._until_quiet = max(0, max(600, offset) - self.silence_ms)
                    if self._continued or self._until_quiet or self.speech_ms >= 30000:
                        events[-1]["truncated"] = True
                    elif self.voiced_ms >= 500:
                        self._gap_ms = self.silence_ms
                    self.in_speech = False
                    self.speech_ms = 0
                    self.voiced_ms = 0
                    self.silence_ms = 0
                    self._voiced_run = 0
        return events


def wav_wrap(pcm: bytes, rate: int = 16000) -> bytes:
    if len(pcm) % 2:
        pcm = pcm[:-1]
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


class DuplexSession:
    """One WebSocket conversation: VAD -> ASR -> turn -> chunked TTS playback."""

    def __init__(self, ws, runtime: "DuplexRuntime", session_id: str, turn_options=None, *,
                 client_speech=False, segmented_audio=False, camera_timeout=4, device_location=False, location_status=False) -> None:
        self.ws = ws
        self.runtime = runtime
        self.session_id = session_id
        self.turn_options = turn_options or {}
        self.state = "idle"
        self.closed = False
        self.ending = False
        self.vad = EnergyVad()
        self.preroll: deque[bytes] = deque(maxlen=20)
        self.audio_tail = b""
        self.control_audio: deque[tuple[bytes, float]] = deque(maxlen=8)
        self.utterance = bytearray()
        self.utterance_generation = 0
        self.turn_task: asyncio.Task | None = None
        self.hangup_probe: asyncio.Task | None = None
        self.next_hangup_probe = 0.0
        self.playback: dict | None = None
        self.speech_lock = asyncio.Lock()
        self.camera_enabled = False
        self.scene = live_senses.Scene(self)
        self.call_only = self.turn_options.get("call_only", False)
        if self.call_only and self.turn_options.get("owner_chat"):
            self.turn_options = dict(self.turn_options, reminder_scope=uuid4().hex)
        self.client_speech = client_speech and not self.call_only
        self.segmented_audio = segmented_audio and self.call_only
        self.camera_timeout = camera_timeout
        self.frame_request = None
        self.location_enabled = device_location
        self.location_status = location_status
        self.last_location = None
        self.weather_pending = None
        self.clarification = None
        self.rhythm_loaded = False
        self.speech_ended_at = 0.0
        self.previous_phrase = None
        self.location_request = None
        self.call_followup_task: asyncio.Task | None = None
        self.heard_call_followup: str | None = None
        self.last_call_activity = time.monotonic()
        self.last_call_audio = None
        self.call_followups_paused = False

    async def send(self, payload: dict) -> None:
        if self.closed:
            return
        try:
            await self.ws.send_json(payload)
        except Exception:
            self.close()

    async def _set_state(self, state: str) -> None:
        self.state = state
        await self.send({"type": "state", "state": state})

    def _stop_playback(self) -> dict | None:
        pb = self.playback
        if pb and not pb["stopped"]:
            pb["stopped"] = True
            pb["done"].set()
            return {"type": "stop_playback", "item_id": pb["item_id"], "playback_id": pb["playback_id"]}
        return None

    async def handle_audio(self, pcm: bytes) -> None:
        if self.closed or self.ending:
            return
        if len(pcm) > 65536:
            await self.send({"type": "error", "detail": "audio_chunk_too_large"})
            return
        if self.call_only and pcm:
            if not self.rhythm_loaded and self.turn_options.get("owner_chat") is True:
                self.rhythm_loaded = True
                await self._refresh_rhythm()
            self.last_call_audio = time.monotonic()
        # A single transport packet may contain the end of one request and
        # part of the next. Preserve the same 20 ms boundaries as the VAD.
        pcm = self.audio_tail + pcm
        complete = len(pcm) - len(pcm) % FRAME_BYTES
        self.audio_tail = pcm[complete:]
        for offset in range(0, complete, FRAME_BYTES):
            if self.closed or self.ending:
                return
            await self._handle_frame(pcm[offset:offset + FRAME_BYTES])

    async def _refresh_rhythm(self):
        try:
            profile = await asyncio.to_thread(language.read, self.runtime.db)
            if not self.vad.in_speech:
                self.vad.endpoint_ms = profile["endpoint_ms"]
        except Exception:
            self.vad.endpoint_ms = 600

    async def _handle_frame(self, pcm: bytes) -> None:
        events = self.vad.push(pcm)
        started = any(e["event"] == "speech_start" for e in events)
        ended = [e for e in events if e["event"] in ("speech_end", "speech_discarded")]
        if started:
            # Ignore a normal exchange or a transport gap. Never splice ASR or replay actions.
            if (self.state not in ("listening", "thinking") or self.playback
                    or time.monotonic() - self.speech_ended_at > 0.65):
                self.vad.continuation_ms = None
            self.utterance_generation = self.scene.generation
            if self.scene.inference and not self.scene.inference.done():
                self.scene.inference.cancel()
                if self.playback and self.playback["item_id"] in self.scene.speakers:
                    if item := self._stop_playback():
                        await self.send(item)
                    await self._set_state("listening")
            self.last_call_activity = time.monotonic()
            if (self.playback and self.playback["kind"] == "initiative"
                    and self.segmented_audio and not self.playback["started"]):
                if item := self._stop_playback():
                    await self.send(item)
            if self.state == "idle":
                await self._set_state("listening")
            self.utterance = bytearray(b"".join(self.preroll))
            self.preroll.clear()
        if self.vad.in_speech or started or ended:
            self.utterance.extend(pcm)
        else:
            self.preroll.append(pcm)
        for event in events:
            await self.send({"type": "vad", **event})
        if self.state == "speaking" and (not self.segmented_audio or (self.playback or {}).get("started")) and (
            (self.vad.in_speech and self.vad.voiced_ms >= 500)
            or any(e["event"] == "speech_end" and e.get("voiced_ms", 0) >= 500 for e in ended)
        ):
            item = self._stop_playback()
            if item:
                await self.send(item)
            await self._set_state("listening")
        for event in ended:
            await self._on_speech_finished(event)

    async def _on_speech_finished(self, event: dict) -> None:
        audio = bytes(self.utterance)
        self.utterance = bytearray()
        if ((self.state == "speaking" or event["event"] == "speech_discarded")
                and self.call_only and self.turn_options.get("owner_chat") is True
                and not event.get("truncated") and 120 <= event.get("voiced_ms", 0) < 500
                and (not self.hangup_probe or self.hangup_probe.done())
                and time.monotonic() >= self.next_hangup_probe):
            # A short command can be shorter than the normal speech/barge-in
            # threshold. Never queue noise or interrupt the current answer on a guess.
            self.next_hangup_probe = time.monotonic() + HANGUP_PROBE_INTERVAL
            self.hangup_probe = asyncio.create_task(self._check_short_hangup(audio))
        if self.state == "speaking":
            # Short burst during playback: backchannel, not a new turn.
            await self.send({"type": "backchannel", "duration_ms": event["duration_ms"]})
            return
        if event["event"] == "speech_discarded":
            if self.state == "listening":
                await self._set_state("idle")
            return
        if self.turn_task and not self.turn_task.done():
            self.turn_task.cancel()
        self.speech_ended_at = time.monotonic()
        segment = dict(event, generation=self.utterance_generation, pause_ms=self.vad.longest_pause_ms,
                       continuation_ms=self.vad.continuation_ms)
        self.turn_task = asyncio.create_task(self._process(audio, segment))

    async def _transcribe(self, audio):
        body = LiveInput(audio_base64=base64.b64encode(wav_wrap(audio)).decode(),
                                  media_type="audio/wav", language="zh")
        return await asyncio.to_thread(self.runtime.voice.transcribe, body)

    async def _check_short_hangup(self, audio):
        try:
            result = await self._transcribe(audio)
        except Exception:
            return  # A discarded sound must never raise a call error.
        if (not self.closed and not self.ending and _final_asr(result) and _local_asr(result)
                and call_intent(result.get("text") or "") == "hang_up"):
            await self._hang_up()

    async def _process(self, audio: bytes, event: dict) -> None:
        await self._set_state("thinking")
        started = time.monotonic()
        try:
            result = await self._transcribe(audio)
        except HTTPException as exc:
            if self.call_only:
                LOG.info("Mobile call ASR returned HTTP %d", exc.status_code)
            await self.send({"type": "asr_error", "detail": str(exc.detail)})
            await self._set_state("idle")
            return
        except Exception:
            if self.call_only:
                LOG.info("Mobile call ASR failed")
            await self.send({"type": "asr_error", "detail": "local_asr_failed"})
            await self._set_state("idle")
            return
        if self.closed or self.ending:
            return
        if not _final_asr(result):
            await self._set_state("idle")
            return
        text = (result.get("text") or "").strip()
        if self.call_only:
            LOG.info("Mobile call ASR %s in %.2fs", "completed" if text else "empty", time.monotonic() - started)
        if not text:
            await self.send({"type": "asr_error", "detail": "empty_transcript"})
            await self._set_state("idle")
            return
        local_command = (self.turn_options.get("owner_chat") is True and event["event"] == "speech_end"
                         and not event.get("truncated") and _local_asr(result))
        if self.call_only:
            intent = call_intent(text)
            if not local_command and self.turn_options.get("owner_chat"):
                self.weather_pending = self.clarification = self.previous_phrase = None
                await self._set_state("idle")
                return
            if intent == "hang_up":
                await self._hang_up()
                return
        if local_command:
            if await self._desktop_intervention(audio, event, text, started):
                return
        if self.call_only and local_command and event.get("voiced_ms") and hasattr(self.runtime.db, "sessions"):
            syllables = len(re.findall(r"[一-鿿]|[A-Za-z]+|[0-9]", text))
            unfinished = re.fullmatch(r"我话?还没[说讲]完[呢啊]?", language.terms.normalize(call_phrase(text)))
            gap = event.get("continuation_ms") if event["voiced_ms"] >= 500 and not intent else None
            if unfinished:
                gap = min(1000, self.vad.endpoint_ms + 80)
            try:
                await asyncio.to_thread(language_profile.observe, self.runtime.db, syllables,
                                        event["voiced_ms"], event.get("pause_ms") or None, gap)
                await self._refresh_rhythm()
            except Exception:
                LOG.warning("Speech rhythm observation unavailable")
            if unfinished:
                await self._set_state("idle")
                return
        if self.closed or self.ending:
            return
        if not self.call_only:
            await self.send({"type": "transcript", "text": text})
        alternate = None
        if (self.call_only and local_command and not intent and hasattr(self.runtime.voice, "alternative")
                and len(audio) <= 12 * 32000
                and (retry := await asyncio.to_thread(language.listen_again, self.runtime.db, text,
                                                      self.weather_pending, self.previous_phrase)) is not None):
            try:
                async with asyncio.timeout(1.6):
                    alternate = await asyncio.to_thread(self.runtime.voice.alternative, wav_wrap(audio), **retry)
            except (HTTPException, TimeoutError, OSError):
                pass
        if not self.closed and not self.ending:
            self._start_turn(text, channel="audio", generation=event.get("generation"), alternate=alternate)

    async def _desktop_intervention(self, audio, event, text, started):
        """Only server-side final ASR enters here, before the camera and model gate."""
        from . import desktop_voice

        # HTTP already checks sequence numbers. Bound identical audio replays
        # on this connection without retaining PCM, transcripts or old replies.
        frames = event["duration_ms"] // 20
        digest = hashlib.blake2s(audio[-frames * FRAME_BYTES:], digest_size=16).digest()
        current = time.monotonic()
        if any(digest == prior and current - at < 10 for prior, at in self.control_audio):
            await self._set_state("idle")
            return True
        marker = (digest, current)
        self.control_audio.append(marker)
        try:
            topic = self.turn_options.get("session_id") or "legacy"
            reply = await asyncio.to_thread(desktop_voice.intervene, self.runtime.db, text, topic)
        except Exception:
            # A control action may already have taken effect. Never retry by
            # routing it as an ordinary chat message or exposing native errors.
            await self.send({"type": "error", "detail": "desktop_control_unavailable"})
            await self._set_state("idle")
            return True
        if self.closed or self.ending:
            return True
        if reply is None:
            self.control_audio.remove(marker)
            return False
        result = {"id": "desktop-" + uuid4().hex, "reply": reply,
                  "model_route": {"provider": "home", "cloud_used": False}}
        await self._deliver_reply(result, started, 0.0)
        return True

    def _start_turn(self, text: str, channel: str = "text", generation=None, alternate=None) -> None:
        current = asyncio.current_task()
        if self.turn_task and self.turn_task is not current and not self.turn_task.done():
            self.turn_task.cancel()
        generation = self.scene.generation if generation is None else generation
        self.turn_task = asyncio.create_task(self._turn_body(text, channel, generation, alternate))

    async def _turn_body(self, text: str, channel: str, generation=None, alternate=None) -> None:
        intent = call_intent(text) if self.call_only else None
        if intent == "hang_up":
            await self._hang_up()
            return
        await self._set_state("thinking")
        started = time.monotonic()
        try:
            options = dict(self.turn_options, perception_channel=channel)
            reading = language.Reading()
            if self.call_only and self.turn_options.get("owner_chat") and channel == "audio":
                if notice := read_tools.local_constraint(text):
                    reading = language.Reading(reply=notice)
                    intent = "language"
                elif not intent:
                    reading = await asyncio.to_thread(language.interpret, self.runtime.db, text,
                                                      self.weather_pending, self.clarification, alternate,
                                                      self.previous_phrase)
                    if reading.city:
                        intent = "city_weather"
                    elif reading.reply:
                        intent = "language"
                    elif reading.hint:
                        options["language_hint"] = reading.hint
                # The raw preceding phrase stays only in this call, for explicit corrections.
                self.previous_phrase = ((time.monotonic()+45, call_phrase(text))
                                        if not intent and len(text) <= 96 else None)
                if intent != "location_status":
                    self.weather_pending = None
                    self.clarification = reading.clarify
            if self.closed or self.ending:
                return
            followup_id = self.heard_call_followup
            if followup_id:
                options["call_followup_id"] = followup_id
                self.heard_call_followup = None
            if self.call_only and initiative.pauses_call_followup(text):
                self.call_followups_paused = True
            changed = generation is not None and generation != self.scene.generation
            inquiry = False
            if options.get("owner_chat") and intent is None and (self.camera_enabled or changed):
                # Check the original question first. Punctuation distinguishes some
                # capability questions from statements. ASR can also add spaces.
                for words in (text, call_phrase(text)):
                    if (chat_capabilities.feature_inquiry(words) or chat_capabilities.asking_for_overview(words)
                            or awareness.capability_list(words)
                            or (self.call_only and channel == "audio" and chat_capabilities.checks_call_audio(words))):
                        text = words
                        inquiry = True
                        break
            if intent is None and changed and not inquiry:
                await self._deliver_reply({"id": "call-"+uuid4().hex, "reply":"镜头状态已改变，请再问一次。"}, started, 0)
                return
            voice_only = self.call_only and (
                language.terms.term_question(call_phrase(text))
                or (self.scene.mode == "natural" and live_senses.conversational(call_phrase(text)))
            )
            if self.camera_enabled and intent is None and not inquiry and not voice_only:
                if self.scene.generation:
                    await self.scene.turn(text)
                    return
                request_id = uuid4().hex
                frame = asyncio.get_running_loop().create_future()
                self.frame_request = (request_id, frame)
                frame_started = time.monotonic()
                try:
                    await self.send({"type": "request_frame", "id": request_id})
                    image = await asyncio.wait_for(frame, self.camera_timeout)
                    if not image:
                        if self.call_only:
                            LOG.info("Mobile call camera did not provide a JPEG")
                        raise HTTPException(422, "camera_frame_unavailable")
                    if self.call_only:
                        LOG.info("Mobile call camera frame accepted in %.2fs", time.monotonic() - frame_started)
                    options["camera_image"] = image
                except TimeoutError:
                    if self.call_only:
                        LOG.info("Mobile call camera frame timed out after %.1fs", self.camera_timeout)
                    raise HTTPException(408, "camera_frame_unavailable")
                finally:
                    if self.frame_request and self.frame_request[0] == request_id:
                        self.frame_request = None
            queue_seconds = 0.0
            if intent:
                if reading.reply:
                    reply = reading.reply
                elif reading.city:
                    city, (day, count, current) = reading.city
                    if city is None:
                        self.weather_pending = (time.monotonic() + WEATHER_FOLLOWUP_SECONDS, reading.city[1])
                        reply = language.clarification_prompt(reading.clarify)
                    else:
                        reply = await read_tools.observe(self.runtime.forecasts, city, (day, count, current))
                elif intent in ("phone_position", "location_status", "local_weather"):
                    reply = await self._phone_position(text)
                else:
                    reply = call_fact(intent, self.turn_options.get("timezone_name"))
                result = {"id": "call-" + uuid4().hex, "reply": reply, "model_route": {"provider": intent}}
                followup_id = None
            else:
                queued_at = time.monotonic()
                async with self.runtime.turn_gate:
                    queue_seconds = time.monotonic() - queued_at
                    result = await self.runtime.run_turn(text, "duplex-" + uuid4().hex, **options)
        except asyncio.CancelledError:
            raise
        except HTTPException as exc:
            await self.send({"type": "error", "detail": str(exc.detail)})
            await self._set_state("idle")
            return
        except Exception:
            await self.send({"type": "error", "detail": "model_failed"})
            await self._set_state("idle")
            return
        if result.get("error") or result.get("status") == "failed":
            await self.send({"type": "error", "detail": str(result.get("error") or "model_failed")})
            await self._set_state("idle")
            return
        if followup_id:
            try:
                initiative.record_call_followup_answer(self.runtime.db, followup_id, result["id"])
            except Exception:
                LOG.exception("Could not save the answer to a call follow-up")
        await self._deliver_reply(result, started, queue_seconds)

    async def _deliver_reply(self, result, started, queue_seconds):
        reply = result.get("reply") or ""
        if self.call_only:
            route = result.get("model_route") or {}
            LOG.info("Mobile call answer generated in %.2fs (queue=%.2fs provider=%s model=%s)",
                     time.monotonic() - started, queue_seconds, route.get("provider", "local"), route.get("model", "-"))
        if not self.call_only:
            await self.send({"type": "reply", "text": reply, "turn_id": result["id"], "route": result.get("model_route")})
        async with self.speech_lock:
            if self.closed:
                return
            if not self.segmented_audio:
                await self._set_state("speaking")
            await self.speak(result["id"], reply, kind="reply")
            self.last_call_activity = time.monotonic()
            if self.state in ("thinking", "speaking"):
                await self._set_state("idle")

    async def _phone_position(self, text):
        intent = call_intent(text)
        check = intent == "location_status"
        purpose = "weather" if intent == "local_weather" else "position"
        phrase = call_phrase(text)
        weather = _weather_request(phrase) if purpose == "weather" and asks_local_weather(phrase) else None
        if weather:
            if not 1 <= weather[1] <= 7:
                return "目前可以查未来 1 至 7 天的逐日预报。"
            # Only keep the requested period and metric. Never carry a fix across turns.
            self.weather_pending = (time.monotonic() + WEATHER_FOLLOWUP_SECONDS, weather)
            if not self.location_enabled or not self.location_status:
                return feedback_text.CITY.say()
        if check and not (self.location_enabled and self.location_status):
            return status_answer()
        if purpose == "weather" and not self.location_status:
            return "查询天气只需要城市。请在新版 iPhone 聊天里查询当地天气。"
        if not self.location_enabled:
            return "这个版本的 App 还无法在通话中传定位，你可以在聊天里用位置功能。"
        request_id = uuid4().hex
        result = asyncio.get_running_loop().create_future()
        self.location_request = (request_id, result, purpose, check)
        try:
            event = {"type": "request_location", "id": request_id}
            if self.location_status:
                event.update(text=text, purpose=purpose, status_only=check)
            await self.send(event)
            try:
                fix = await asyncio.wait_for(result, timeout=33)
            except TimeoutError:
                LOG.info("Mobile call received no phone location response before timeout")
                fix = DeviceLocation(purpose=purpose, status="unavailable")
        finally:
            if self.location_request and self.location_request[0] == request_id:
                self.location_request = None
        if check:
            last = getattr(self, "last_location", None)
            if fix.status in ("denied", "restricted", "undetermined", "authorized") and (
                    fix.status != "authorized" or last and last[0] not in ("precise", "approximate", "city")):
                self.last_location = None
            return status_answer(fix.status, last[0] if last and time.monotonic() - last[1] < 180 else None)
        reply, route = await location_answer(fix, phrase,
                                            self.runtime.forecasts if purpose == "weather" else None,
                                            prefer_current=bool(weather and weather[2]))
        if weather and route.get("weather_city"):
            self.weather_pending = None
        if "location_result" not in route:
            return reply
        self.last_location = (route["location_result"], time.monotonic())
        if purpose == "weather":
            return reply.partition("[预报来源")[0].strip()
        if fix.status in ("precise", "approximate") and "过期" not in reply and (fix.address or fix.city):
            place = (fix.address if fix.status == "precise" else None) or fix.city
            if place and not any(word in text for word in ("经纬度", "經緯度")):
                return f"你现在{'大约' if fix.status == 'approximate' else ''}在{place}。"
        return reply

    async def _hang_up(self):
        if self.ending or self.closed:
            return
        self.ending = True
        self.call_followups_paused = True
        self.scene.close()
        if self.turn_task and self.turn_task is not asyncio.current_task() and not self.turn_task.done():
            self.turn_task.cancel()
        if item := self._stop_playback():
            await self.send(item)
        await self._set_state("ending")
        try:
            async with asyncio.timeout(FAREWELL_TIMEOUT):
                async with self.speech_lock:
                    await self.speak("farewell-" + uuid4().hex, "好，再见。", kind="farewell")
        except TimeoutError:
            pass
        if not self.closed:
            await self.send({"type": "call_ended", "reason": "user_hangup"})
            self.close()
            if isinstance(self.ws, WebSocket):
                await self.ws.close(code=1000)

    async def speak(self, item_id: str, text: str, kind: str) -> str:
        text = spoken_answer(text)
        if len(text) > 600:
            pointer = "完整内容可以在后台任务里查看。" if kind == "work" else "完整内容见文字回复。"
            text = next(bounded_phrases(text, 600)) + "……" + pointer
        chunks = split_sentences(text)
        pb = {
            "item_id": item_id,
            "playback_id": uuid4().hex,
            "kind": kind,
            "total": len(chunks),
            "acknowledged": set(),
            "text_only": set(),
            "started": False,
            "playback_failed": False,
            "stopped": False,
            "done": asyncio.Event(),
        }
        self.playback = pb
        try:
            if not chunks:
                pb["done"].set()
            for seq, chunk in enumerate(chunks):
                if pb["stopped"] or (kind == "initiative" and (
                        self.vad.in_speech or not initiative.call_followup_playable(self.runtime.db, item_id))):
                    pb["stopped"] = True
                    break
                track = None
                audio_b64 = None
                if not self.client_speech:
                    try:
                        audio, track = await asyncio.to_thread(self._prepare_speech, chunk)
                        audio_b64 = base64.b64encode(audio).decode()
                    except Exception:
                        pass  # Legacy clients can still display the text.
                if pb["stopped"] or (kind == "initiative" and (
                        self.vad.in_speech or not initiative.call_followup_playable(self.runtime.db, item_id))):
                    pb["stopped"] = True
                    break
                if not audio_b64 and not self.client_speech:
                    pb["text_only"].add(seq)
                part_size = 3072
                fragment_count = (len(audio_b64) + part_size - 1) // part_size if self.segmented_audio and audio_b64 else 0
                await self.send({
                    **({"generation": self.scene.speakers[item_id]} if item_id in self.scene.speakers else {}),
                    "type": "speech", "item_id": item_id, "playback_id": pb["playback_id"], "kind": kind,
                    "seq": seq, "total": len(chunks), "text": "" if self.call_only else chunk,
                    "audio_base64": None if fragment_count else audio_b64,
                    **({"performance": track} if track and audio_b64 else {}),
                    "audio_parts": fragment_count, "sample_rate": 22050,
                    "final": seq == len(chunks) - 1,
                })
                for index in range(fragment_count):
                    if self.closed or pb["stopped"]:
                        break
                    offset = index * part_size
                    await self.send({"type": "speech_audio", "playback_id": pb["playback_id"], "seq": seq,
                                     "index": index, "audio": audio_b64[offset:offset + part_size]})
                if self.call_only and audio_b64 and not self.closed and not pb["stopped"]:
                    LOG.info("Mobile call audio sent (part count=%d)", fragment_count or 1)
            if not pb["stopped"]:
                try:
                    await asyncio.wait_for(pb["done"].wait(), timeout=180)
                except asyncio.TimeoutError:
                    pb["stopped"] = True
            if pb["playback_failed"]:
                return "failed"
            if pb["stopped"]:
                return "interrupted"
            return "displayed" if pb["text_only"] else "played"
        finally:
            if self.playback is pb:
                self.playback = None

    async def watch_call_followups(self) -> None:
        topic = self.turn_options["session_id"]
        next_check = self.last_call_activity
        while not self.closed and not self.call_followups_paused:
            await asyncio.sleep(0.5)
            current = time.monotonic()
            if (current < next_check or current - self.last_call_activity < CALL_FOLLOWUP_IDLE_SECONDS
                    or self.last_call_audio is None or current - self.last_call_audio > 5
                    or not self.can_deliver()):
                continue
            next_check = current + 20
            try:
                item = initiative.reserve_call_followup(self.runtime.db, topic)
            except Exception:
                LOG.exception("Could not select an in-call follow-up")
                continue
            if not item:
                continue
            outcome = None
            try:
                async with self.speech_lock:
                    if not self.closed and not self.vad.in_speech and self.state == "idle":
                        if not self.segmented_audio:
                            await self._set_state("speaking")
                        outcome = await self.speak(item["id"], item["question"], kind="initiative")
                        if self.state == "speaking":
                            await self._set_state("idle")
            finally:
                if initiative.finish_call_followup(self.runtime.db, item["id"], outcome == "played"):
                    self.heard_call_followup = item["id"]
            return

    def _synthesize(self, text: str) -> bytes:
        return self.runtime.voice.speak(text)

    def _prepare_speech(self, text):
        started = time.monotonic()
        audio = self._synthesize(text)
        try:
            track = performance.score(audio)
        except Exception:
            track = None  # Optional visuals must never drop a spoken reply.
        if self.call_only and audio.startswith(b"RIFF"):
            audio = compact_voice(audio)[1]
            LOG.info("Mobile call audio generated in %.2fs (%d bytes)", time.monotonic() - started, len(audio))
        return audio, track

    def ack(self, item_id: str, seq: int, played: bool, playback_id: str | None = None, outcome=None) -> None:
        pb = self.playback
        if not pb or pb["item_id"] != item_id:
            return
        if playback_id is not None and playback_id != pb["playback_id"]:
            return
        if type(played) is not bool or type(seq) is not int or not 0 <= seq < pb["total"]:
            return
        displayed = outcome == "displayed" and seq in pb["text_only"]
        if pb["stopped"]:
            return
        if self.call_only:
            LOG.info("Mobile call playback %s", "played" if played else "failed" if outcome == "failed" else "stopped")
        if outcome == "failed" or (not played and not displayed):
            pb["playback_failed"] = outcome == "failed"
            pb["stopped"] = True
            pb["done"].set()
            return
        pb["acknowledged"].add(seq)
        if len(pb["acknowledged"]) >= pb["total"]:
            pb["done"].set()

    async def interrupt(self) -> None:
        item = self._stop_playback()
        if item:
            await self.send(item)
        if self.turn_task and not self.turn_task.done():
            self.turn_task.cancel()
        await self._set_state("idle")

    async def handle_json(self, msg: dict) -> None:
        kind = msg.get("type")
        if self.closed or (self.ending and kind not in ("playback_ack", "playback_started")):
            return
        if kind == "text":
            text = str(msg.get("text") or "").strip()[:16000]
            if not text:
                await self.send({"type": "error", "detail": "empty_text"})
                return
            if self.state == "speaking":
                item = self._stop_playback()
                if item:
                    await self.send(item)
            self._start_turn(text)
        elif kind == "camera_mode":
            if not self.turn_options.get("owner_chat") or self.turn_options.get("routing") != "local_only":
                await self.send({"type": "error", "detail": "owner_camera_required"})
                return
            await self.scene.configure(msg)
        elif kind == "camera_frame":
            if self.scene.generation:
                self.scene.receive(msg)
                return
            if self.camera_enabled and self.frame_request and msg.get("id") == self.frame_request[0]:
                future = self.frame_request[1]
                if not future.done():
                    image = msg.get("jpeg")
                    future.set_result(image if valid_camera_jpeg(image) else None)
        elif kind == "device_location":
            if self.location_request and msg.get("id") == self.location_request[0]:
                future = self.location_request[1]
                try:
                    fix = DeviceLocation.model_validate(msg.get("location"))
                except ValidationError:
                    return
                purpose, check = self.location_request[2:]
                valid = (fix.status in ("authorized", "undetermined", "restricted", "denied", "unavailable")
                         if check else fix.status not in ("authorized", "undetermined"))
                if not future.done() and fix.purpose == purpose and valid:
                    LOG.info("Mobile call phone location result: %s", fix.status)
                    future.set_result(fix)
        elif kind == "interrupt":
            await self.interrupt()
        elif kind == "playback_ack":
            self.ack(msg.get("item_id"), msg.get("seq"), msg.get("played"), msg.get("playback_id"), msg.get("outcome"))
        elif kind == "playback_started" and self.segmented_audio:
            if (pb := self.playback) and pb["playback_id"] == msg.get("playback_id") and not pb["stopped"]:
                pb["started"] = True
                LOG.info("Mobile call playback started")
                if not self.ending:
                    await self._set_state("speaking")
        elif kind == "delegate":
            text = str(msg.get("text") or "").strip()[:16000]
            if not text:
                await self.send({"type": "error", "detail": "empty_text"})
                return
            work = self.runtime.delegate(text, self.session_id, self.turn_options)
            await self.send({"type": "work", "work": work})
        elif kind == "ping":
            await self.send({"type": "pong"})
        else:
            await self.send({"type": "error", "detail": "unknown_message_type"})

    def can_deliver(self) -> bool:
        return (
            not self.closed
            and self.state == "idle"
            and self.playback is None
            and not self.speech_lock.locked()
            and (self.turn_task is None or self.turn_task.done())
            and not self.vad.in_speech
        )

    def close(self) -> None:
        self.closed = True
        self.weather_pending = self.clarification = self.previous_phrase = None
        self.scene.close()
        live_priority.stop(self)
        if self.hangup_probe and self.hangup_probe is not asyncio.current_task() and not self.hangup_probe.done():
            self.hangup_probe.cancel()
        if self.turn_task and self.turn_task is not asyncio.current_task() and not self.turn_task.done():
            self.turn_task.cancel()
        if self.call_followup_task and not self.call_followup_task.done():
            self.call_followup_task.cancel()
        self._stop_playback()
        self.runtime.sessions.discard(self)


class DuplexRuntime:
    """Background work lifecycle: QUEUED -> RUNNING -> COMPLETED -> DELIVERING -> DELIVERED.

    COMPLETED only means the answer exists; DELIVERED requires playback
    acknowledgments. An active originating session gets the result when idle.
    """

    def __init__(self, db, service, run_turn, voice) -> None:
        self.db = db
        self.service = service
        self.run_turn = run_turn
        self.voice = voice
        self.works: dict[str, asyncio.Task] = {}
        self.sessions: set[DuplexSession] = set()
        self.turn_gate = asyncio.Lock()
        self.poll_interval = 0.5
        if not getattr(db, "standby", False):
            self._recover()

    def _recover(self) -> None:
        with self.db.tx() as s:
            for row in self.service.rows(s, "duplex_work"):
                data = json.loads(row.payload)
                state = data.get("state")
                if state == "DELIVERING":
                    data["state"] = "COMPLETED"
                elif state in ("QUEUED", "RUNNING", "CANCELLING"):
                    data["state"] = "FAILED"
                    data["error"] = "process_restarted"
                else:
                    continue
                row.payload = json.dumps(data, ensure_ascii=False)
                row.revision += 1
                self.db.emit(s, row.scope, "duplex.work_state", {"id": row.id, "state": data["state"]})

    def _set_work_state(self, work_id: str, state: str, expect: str | None = None, **extra) -> dict:
        with self.db.tx() as s:
            row = self.service.get(s, work_id, "duplex_work")
            data = json.loads(row.payload)
            if expect is not None and data.get("state") != expect:
                fail(409, "work_state_conflict")
            data["state"] = state
            data.update(extra)
            row.payload = json.dumps(data, ensure_ascii=False)
            row.revision += 1
            self.db.emit(s, row.scope, "duplex.work_state", {"id": work_id, "state": state})
            return view(row)

    def _work_view(self, work_id: str) -> dict:
        with self.db.sessions() as s:
            return view(self.service.get(s, work_id, "duplex_work"))

    def delegate(self, text: str, session_id: str, turn_options=None) -> dict:
        with self.db.tx() as s:
            row = self.db.add(s, "owner", "duplex_work", {
                "text": text, "state": "QUEUED", "origin_session": session_id,
            })
            self.db.emit(s, "owner", "duplex.work_created", {"id": row.id})
            work = view(row)
        self.works[row.id] = asyncio.create_task(self._work(row.id, text, turn_options))
        return work

    async def _work(self, work_id: str, text: str, turn_options=None) -> None:
        try:
            self._set_work_state(work_id, "RUNNING", expect="QUEUED")
            loop = asyncio.get_running_loop()
            deadline = loop.time() + 120
            while True:
                try:
                    async with self.turn_gate:
                        options = dict(turn_options or {}, perception_channel="text")
                        result = await self.run_turn(text, "duplex-work-" + work_id, **options)
                    break
                except HTTPException as exc:
                    busy = exc.status_code == 409 and str(exc.detail) == "scope_has_pending_turn"
                    if busy and loop.time() < deadline:
                        await asyncio.sleep(1)
                        continue
                    self._set_work_state(work_id, "FAILED", error="busy_timeout" if busy else str(exc.detail))
                    return
                except Exception:
                    self._set_work_state(work_id, "FAILED", error="model_failed")
                    return
            if result.get("error") or result.get("status") == "failed":
                self._set_work_state(work_id, "FAILED", error=str(result.get("error") or "model_failed"))
                return
            self._set_work_state(work_id, "COMPLETED", result={
                "reply": result.get("reply") or "",
                "turn_id": result["id"],
            }, completed_at=now())
            await self._deliver(work_id)
        except asyncio.CancelledError:
            self._cancel_cleanup(work_id)
        finally:
            self.works.pop(work_id, None)

    def _cancel_cleanup(self, work_id: str) -> None:
        try:
            data = self._work_view(work_id)
            if data.get("state") in ("DELIVERED", "DISPLAYED", "PLAYBACK_FAILED", "FAILED", "CANCELLED"):
                return
            self._set_work_state(work_id, "CANCELLED", cancelled_at=now())
        except Exception:
            pass

    async def _deliver(self, work_id: str) -> None:
        while True:
            data = self._work_view(work_id)
            if data.get("state") != "COMPLETED":
                return
            origin = next(
                (s for s in self.sessions if s.session_id == data.get("origin_session") and not s.closed),
                None,
            )
            session = origin or next((s for s in self.sessions if s.can_deliver()), None)
            if session is None or not session.can_deliver():
                await asyncio.sleep(self.poll_interval)
                continue
            try:
                self._set_work_state(work_id, "DELIVERING", expect="COMPLETED", delivering_to=session.session_id)
            except HTTPException:
                continue
            async with session.speech_lock:
                if (
                    session.closed or session.state != "idle" or session.playback is not None
                    or session.vad.in_speech
                    or (session.turn_task is not None and not session.turn_task.done())
                ):
                    try:
                        self._set_work_state(work_id, "COMPLETED", expect="DELIVERING")
                    except HTTPException:
                        return
                    await asyncio.sleep(self.poll_interval)
                    continue
                await session._set_state("speaking")
                reply = (data.get("result") or {}).get("reply") or ""
                outcome = await session.speak(work_id, "你之前让我处理的事有结果了：" + reply, kind="work")
                if session.state == "speaking":
                    await session._set_state("idle")
            if outcome in ("displayed", "failed"):
                state = "DISPLAYED" if outcome == "displayed" else "PLAYBACK_FAILED"
                try:
                    self._set_work_state(work_id, state, expect="DELIVERING")
                except HTTPException:
                    pass
                return
            if outcome == "played":
                try:
                    self._set_work_state(work_id, "DELIVERED", expect="DELIVERING", delivered_at=now())
                except HTTPException:
                    pass
                return
            try:
                self._set_work_state(work_id, "COMPLETED", expect="DELIVERING")
            except HTTPException:
                return
            await asyncio.sleep(self.poll_interval)

    def adopt_completed(self, session: DuplexSession) -> None:
        if session.call_only and session.turn_options.get("owner_chat") and session.call_followup_task is None:
            live_priority.start(self.db, session)
            session.call_followup_task = asyncio.create_task(session.watch_call_followups())
        for work in self.service.list("duplex_work"):
            if work.get("state") == "COMPLETED" and work["id"] not in self.works:
                self.works[work["id"]] = asyncio.create_task(self._deliver_guarded(work["id"]))

    async def _deliver_guarded(self, work_id: str) -> None:
        try:
            await self._deliver(work_id)
        except asyncio.CancelledError:
            self._cancel_cleanup(work_id)
        finally:
            self.works.pop(work_id, None)

    async def cancel_work(self, work_id: str) -> dict:
        data = self._work_view(work_id)
        state = data.get("state")
        if state in ("DELIVERED", "DISPLAYED", "PLAYBACK_FAILED", "CANCELLED", "FAILED"):
            fail(409, "work_not_cancellable")
        if state == "DELIVERING":
            target = data.get("delivering_to")
            for session in self.sessions:
                if session.session_id == target:
                    item = session._stop_playback()
                    if item:
                        await session.send(item)
        task = self.works.get(work_id)
        if task and not task.done():
            self._set_work_state(work_id, "CANCELLING", expect=state)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass
            if self._work_view(work_id).get("state") == "CANCELLING":
                self._set_work_state(work_id, "CANCELLED", cancelled_at=now())
        else:
            self._set_work_state(work_id, "CANCELLED", expect=state, cancelled_at=now())
        return self._work_view(work_id)

    def status(self) -> dict:
        counts: dict[str, int] = {}
        for work in self.service.list("duplex_work"):
            state = work.get("state") or "UNKNOWN"
            counts[state] = counts.get(state, 0) + 1
        return {
            "active_sessions": len(self.sessions),
            "works": counts,
            "voice": self.voice.status(),
            "full_duplex": True,
            "barge_in": "energy_vad_500ms",
            "backchannel": "short_burst_ignored",
        }
