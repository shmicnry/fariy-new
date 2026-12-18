"""Transient 25 Hz expression track for Fairy's own TTS. No text or microphone input."""
import base64
import io
import math
import struct
import sys
import wave
from array import array


def score(wav):
    """One byte/frame. Six bits jaw excursion, two bits spectral brightness."""
    if not isinstance(wav, bytes) or len(wav) > 4_000_000:
        return None
    try:
        with wave.open(io.BytesIO(wav)) as src:
            rate, count = src.getframerate(), src.getnframes()
            if (src.getnchannels() != 1 or src.getsampwidth() != 2 or
                    not 8000 <= rate <= 48000 or not 0 < count <= 40 * rate):
                return None
            samples = array("h", src.readframes(count))
    except (EOFError, wave.Error, ValueError, struct.error, OverflowError):
        return None
    if len(samples) != count:
        return None
    if sys.byteorder != "little":
        samples.byteswap()
    # Decimate for a cheap envelope. Difference energy estimates brightness,
    # not phoneme identity. Normalize within this clip and respect silent gaps.
    rows = []
    step = max(1, rate // 12000)
    for i in range((count * 25 + rate - 1) // rate):
        block = samples[i*rate//25:(i+1)*rate//25:step]
        power = sum(x*x for x in block)
        high = sum((x-y)**2 for x, y in zip(block, block[1:]))
        brightness = math.sqrt(high/max(power, 1)) * rate/step
        rows.append((math.sqrt(power/len(block)), min(3, int(brightness / 3000))))
    ceiling = max(1000, sorted(v for v, _ in rows)[int(.92*len(rows))])
    data = bytes(0 if v < max(115, ceiling*.035) else
                 (color << 6) | round(63*min(1, v/ceiling)**.65) for v, color in rows)
    return {"v": 1, "frames": base64.b64encode(data).decode("ascii")}
