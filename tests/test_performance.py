"""V28 Speech metadata uses synthetic output only, before mobile AAC compression."""
import asyncio
import base64
import math
import struct

from fairy import performance
from tests.test_call_hangup import call_with_asr
from tests.test_duplex import SILENT, wav_wrap


def tone(frequency):
    return struct.pack("<3200h", *(int(8200 * math.sin(2 * math.pi * frequency * i / 16000)) for i in range(3200)))


def test_mouth_silence_band_and_duration():
    data = SILENT*10 + tone(210) + tone(3200) + SILENT*10
    track = performance.score(wav_wrap(data))
    frames = base64.b64decode(track["frames"])
    assert track["v"] == 1 and len(frames) == 20
    assert not any(frames[:5]+frames[-5:])
    assert frames[7] & 63 and frames[12] & 63
    assert frames[7] >> 6 != frames[12] >> 6


def test_unsupported_and_truncated_audio_have_no_animation():
    for data in (b"", b"RIFF", b"not wav", wav_wrap(tone(280))[:-30], wav_wrap(SILENT*2300)):
        assert performance.score(data) is None


def test_real_mobile_speech_keeps_track_with_header_only(monkeypatch):
    async def run():
        call, events, _ = call_with_asr("")
        del call._synthesize
        call.runtime.voice.speak = lambda text: wav_wrap(tone(260)*5)
        monkeypatch.setattr("fairy.duplex.compact_voice", lambda raw: (".m4a", b"x"*6000))
        assert await asyncio.wait_for(call.speak("bye", "再见", "farewell"), 2) == "played"
        first, *chunks = [e for e in events if e["type"].startswith("speech")]
        assert first["text"] == "" and first["audio_parts"] == len(chunks) > 1
        assert len(base64.b64decode(first["performance"]["frames"])) == 25
        assert all("performance" not in e for e in chunks)
    asyncio.run(run())
