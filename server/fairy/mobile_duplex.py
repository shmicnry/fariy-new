"""Short HTTP requests carry the existing full-duplex session for iPhone calls."""

import asyncio
import base64
import json
import logging
import struct
import zlib
from collections import deque
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from .device_location import DeviceLocation

from .duplex import DuplexSession
from .service import fail
from .store import Record

LOG = logging.getLogger("uvicorn.error")
MAX_PCM_BYTES = 64000
MAX_AUDIO_REORDER = 3


def _mulaw_pair(code):
    value = code ^ 0xFF
    sample = (((value & 0x0F) * 8 + 132) << ((value >> 4) & 7)) - 132
    sample = -sample if value & 0x80 else sample
    return struct.pack("<hh", sample, sample)


# Expand narrowband µ-law to the 16 kHz PCM used by the existing VAD and ASR.
MULAW_PAIRS = tuple(map(_mulaw_pair, range(256)))


class MobileCallStart(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: str = Field(min_length=1, max_length=64)
    timezone: str = Field(default="UTC", max_length=128)
    call_id: str | None = Field(default=None, pattern=r"^mc-[0-9a-f]{32}$")
    device_location: bool = False
    location_status: bool = False
    history_id: UUID | None = None
    call_mode: Literal["voice", "video"] = "voice"


class MobileCallAudio(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sequence: int = Field(ge=0, le=2147483647)
    pcm: str = Field(min_length=4, max_length=85336)
    encoding: Literal["pcm", "deflate", "mulaw_8k", "mulaw_8k_deflate"] = "pcm"

    def decode(self):
        try:
            encoded = base64.b64decode(self.pcm, validate=True)
            compact = self.encoding.startswith("mulaw_8k")
            limit = MAX_PCM_BYTES // 4 if compact else MAX_PCM_BYTES
            if self.encoding.endswith("deflate"):
                decoder = zlib.decompressobj(wbits=-15)
                wire = decoder.decompress(encoded, limit + 1)
                if not decoder.eof or decoder.unused_data:
                    fail(422, "invalid_call_pcm")
            else:
                wire = encoded
        except (ValueError, zlib.error):
            fail(422, "invalid_call_pcm")
        if not 0 < len(wire) <= limit or (not compact and len(wire) % 2):
            fail(422, "invalid_call_pcm")
        pcm = b"".join(map(MULAW_PAIRS.__getitem__, wire)) if compact else wire
        return pcm, len(encoded)


UnitCoordinate = Annotated[float, Field(ge=0, le=1, strict=True)]
LabelBox = tuple[UnitCoordinate, UnitCoordinate, UnitCoordinate, UnitCoordinate]


class MobileCallControl(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["camera_mode", "camera_frame", "device_location", "playback_started", "playback_ack"]
    enabled: bool | None = None
    generation: int | None = Field(default=None, ge=1, le=2147483647)
    lens: Literal["front","back"] | None = None
    watch: Literal["once","quiet","active","natural"] | None = None
    volume_labels: list[Annotated[str, Field(max_length=20)]] | None = Field(default=None, max_length=4)
    label_regions: list[LabelBox] | None = Field(default=None, max_length=4)
    point_x: float | None = Field(default=None, ge=0, le=1)
    point_y: float | None = Field(default=None, ge=0, le=1)
    age_ms: int | None = Field(default=None, ge=0, le=2000)
    id: str | None = Field(default=None, max_length=64)
    jpeg: str | None = Field(default=None, max_length=400000)
    location: DeviceLocation | None = None
    item_id: str | None = Field(default=None, max_length=64)
    playback_id: str | None = Field(default=None, max_length=64)
    seq: int | None = Field(default=None, ge=0, le=600)
    played: bool | None = None
    outcome: Literal["played", "failed"] | None = None


class MobileCall:
    def __init__(self, registry, owner, start):
        self.registry = registry
        self.owner = owner
        self.parameters = start
        self.id = start.call_id or "mc-" + uuid4().hex
        self.topic = start.session_id
        self.events = deque(maxlen=128)
        self.consumed = 0
        self.drained = asyncio.Event()
        self.cursor = 0
        self.changed = asyncio.Event()
        self.audio_lock = asyncio.Lock()
        self.audio_sequence = 0
        self.audio_pending = {}
        self.ended = False
        self.session = DuplexSession(self, registry.duplex, self.id,
                                     {"session_id": self.topic, "routing": "local_only", "owner_chat": True,
                                      "call_only": True, "timezone_name": start.timezone},
                                     segmented_audio=True, camera_timeout=16, device_location=start.device_location,
                                     location_status=start.location_status)
        self.loop = asyncio.get_running_loop()
        self.last_audio = self.loop.time()
        self.first_audio = None
        self.summary_saved = False
        self.expires = 0
        self.touch()
        self.expiry = self.loop.call_at(self.expires, self.expire)

    def touch(self):
        self.expires = self.loop.time() + 30

    def ready(self):
        return {"type": "ready", "session_id": self.id, "topic_id": self.topic,
                "routing": "local_only", "mobile_call": True, "voice": self.registry.duplex.voice.status(),
                "capabilities": {"camera_frames": True, "live_vision": True, "natural_vision": True,
                                 "audio_deflate": True, "audio_mulaw_8k": True}}

    async def accept_audio(self, sequence, pcm, wire_bytes):
        async with self.audio_lock:
            if sequence < self.audio_sequence:
                return
            if sequence > self.audio_sequence + MAX_AUDIO_REORDER:
                fail(409, "call_audio_sequence_gap")
            self.audio_pending.setdefault(sequence, (pcm, wire_bytes, self.loop.time()))
            while self.audio_sequence in self.audio_pending:
                pcm, wire_bytes, arrived = self.audio_pending.pop(self.audio_sequence)
                if self.first_audio is None:
                    self.first_audio = arrived - len(pcm) / 32000
                gap = max(0, arrived - self.last_audio)
                if self.audio_sequence < 12 or gap > 3:
                    peak = max(abs(sample) for (sample,) in struct.iter_unpack("<h", pcm))
                    LOG.info("Call input packet=%d gap=%.2fs audio_ms=%d bytes=%d peak=%d",
                             self.audio_sequence, gap, len(pcm) // 32, wire_bytes, peak)
                self.last_audio = max(self.last_audio, arrived)
                # Keep VAD timing and pre-roll independent of HTTP packet sizes.
                for offset in range(0, len(pcm), 3200):
                    await self.session.handle_audio(pcm[offset:offset + 3200])
                self.audio_sequence += 1

    def expire(self):
        if self.expires > self.loop.time():
            self.expiry = self.loop.call_at(self.expires, self.expire)
            return
        self.close()

    def save_summary(self, result):
        if not self.parameters.history_id or self.summary_saved:
            return
        key = "call-history-" + self.parameters.history_id.hex
        media_type = "call_" + self.parameters.call_mode
        title = "视频通话" if self.parameters.call_mode == "video" else "语音通话"
        connected = self.first_audio is not None
        end = self.last_audio if result == "interrupted" else self.loop.time()
        duration = max(0, end - self.first_audio) if connected else 0
        db = self.registry.duplex.db
        try:
            with db.tx() as database:
                row = database.get(Record, key)
                data = json.loads(row.payload) if row else {"session_id": self.topic, "media_type": media_type}
                if row and (row.scope != "owner" or row.kind != "turn" or row.status != "call_summary"
                            or data.get("session_id") != self.topic or data.get("media_type") != media_type):
                    return
                total = data.get("call_duration", 0) + duration
                connected = connected or data.get("call_connected", False)
                if connected:
                    minutes, seconds = divmod(int(total), 60)
                    detail = f"{minutes:02}:{seconds:02}"
                    if result == "interrupted":
                        detail = f"连接中断 · {detail}"
                else:
                    detail = "未接通" if result == "interrupted" else "已取消"
                data.update(text=f"{title} · {detail}", call_duration=total, call_connected=connected)
                if row:
                    row.payload = json.dumps(data, ensure_ascii=False)
                    row.revision += 1
                else:
                    row = db.add(database, "owner", "turn", data, status="call_summary")
                    row.id = key
            self.summary_saved = True
        except Exception:
            LOG.exception("Could not save a mobile call summary")

    def close(self, result="interrupted"):
        self.save_summary(result)
        self.expiry.cancel()
        self.session.close()
        self.drained.set()
        self.changed.set()
        self.registry.calls.pop(self.id, None)

    async def send_json(self, payload):
        if self.ended:
            return
        # Reserve event space for interrupts and camera changes. Never evict the
        # speech header before a slow HTTP consumer has requested the next page.
        if payload["type"] == "speech_audio":
            while self.cursor - self.consumed >= 96:
                if self.session.closed or (self.session.playback or {}).get("stopped"):
                    return
                self.drained.clear()
                try:
                    await asyncio.wait_for(self.drained.wait(), 8)
                except TimeoutError:
                    self.close()
                    return
        if payload["type"] == "call_ended":
            self.save_summary("finished")
        self.cursor += 1
        self.events.append((self.cursor, payload))
        self.changed.set()
        if payload["type"] == "call_ended":
            self.ended = True
            self.expires = self.loop.time() + 12
            self.expiry.cancel()
            self.expiry = self.loop.call_at(self.expires, self.expire)

    async def page(self, after, audio_batch=False):
        if self.consumed < after <= self.cursor:
            self.consumed = after
            self.drained.set()
        if after == self.cursor and not self.session.closed:
            self.changed.clear()
            try:
                await asyncio.wait_for(self.changed.wait(), 3)
            except TimeoutError:
                pass
        if self.ended and after < self.cursor:
            # No more media can play after hang-up. Send a terminal page even
            # when the phone is behind, preserving cursor delta == event count.
            return {"cursor": after + 1, "events": [self.events[-1][1]]}
        if self.session.closed:
            fail(404, "call_closed")
        if after > self.cursor or (self.events and after < self.events[0][0] - 1):
            fail(409, "call_event_cursor_expired")
        waiting = [(cursor, row) for cursor, row in self.events if cursor > after]
        rows = waiting[:2]
        if audio_batch and rows and rows[0][1]["type"] == "speech_audio":
            first = rows[0][1]
            rows = []
            for cursor, event in waiting[:4]:
                if (event["type"] != "speech_audio" or event["playback_id"] != first["playback_id"]
                        or event["seq"] != first["seq"]):
                    break
                rows.append((cursor, event))
        return {"cursor": rows[-1][0] if rows else after, "events": [row for _, row in rows]}


class MobileCalls:
    def __init__(self, duplex):
        self.duplex = duplex
        self.calls = {}

    def close(self):
        for call in list(self.calls.values()):
            call.close()

    def routes(self, auth, owner_only):
        api = APIRouter(prefix="/duplex/mobile")

        def owner(principal):
            owner_only(principal)
            return principal.get("web_session")

        def find(call_id, principal, *, allow_ended=False):
            identity = owner(principal)
            call = self.calls.get(call_id)
            if not call or call.owner != identity or (call.session.closed and not (allow_ended and call.ended)):
                fail(404, "call_closed")
            if not call.ended:
                call.touch()
            return call

        @api.post("")
        async def start_mobile_call(body: MobileCallStart, principal=Depends(auth)):
            identity = owner(principal)
            if existing := self.calls.get(body.call_id):
                existing = find(existing.id, principal)
                if existing.parameters != body:
                    fail(409, "call_parameters_changed")
                return existing.ready()
            with self.duplex.db.sessions() as database:
                self.duplex.service.active_topic(database, body.session_id)
            for previous in list(self.calls.values()):
                if previous.owner == identity:
                    previous.close()
            if len(self.calls) >= 8:
                fail(429, "too_many_active_calls")
            call = MobileCall(self, identity, body)
            self.calls[call.id] = call
            self.duplex.sessions.add(call.session)
            self.duplex.adopt_completed(call.session)
            return call.ready()

        @api.get("/{call_id}")
        async def recover_mobile_call(call_id: str, response: Response, principal=Depends(auth)):
            response.headers["Cache-Control"] = "no-store"
            return find(call_id, principal).ready()

        @api.get("/{call_id}/events")
        async def mobile_call_events(call_id: str, response: Response, after: int = Query(0, ge=0),
                                     audio_batch: bool = False, principal=Depends(auth)):
            response.headers["Cache-Control"] = "no-store"
            return await find(call_id, principal, allow_ended=True).page(after, audio_batch)

        @api.post("/{call_id}/audio")
        async def mobile_call_audio(call_id: str, body: MobileCallAudio, principal=Depends(auth)):
            call = find(call_id, principal, allow_ended=True)
            if not call.ended:
                pcm, wire_bytes = body.decode()
                await call.accept_audio(body.sequence, pcm, wire_bytes)
            return {"ok": True}

        @api.post("/{call_id}/control")
        async def mobile_call_control(call_id: str, body: MobileCallControl, principal=Depends(auth)):
            call = find(call_id, principal, allow_ended=True)
            if not call.ended:
                await call.session.handle_json(body.model_dump(exclude_none=True))
            return {"ok": True}

        @api.delete("/{call_id}")
        async def end_mobile_call(call_id: str, interrupted: bool = False, principal=Depends(auth)):
            find(call_id, principal, allow_ended=True).close("interrupted" if interrupted else "finished")
            return {"ok": True}

        return api
