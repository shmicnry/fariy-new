"""Local speech worker. Uses the optional MLX interpreter and local weights."""
import io
import math
import socket
import struct
import sys
import wave
from pathlib import Path


def read_exact(stream, size):
    parts = bytearray()
    while len(parts) < size:
        part = stream.recv(size - len(parts))
        if not part:
            raise EOFError
        parts.extend(part)
    return bytes(parts)


BREEZE_PROFILE = "breeze-young-clean"


def voice_paths(root, profile):
    if profile == BREEZE_PROFILE:
        return root / "models/fairy-breeze", root / "identity/voice" / profile / "reference.wav"
    if profile == "qwen":
        return root / "models/fairy-tts", root / "identity/voice/reference.wav"
    raise ValueError("unsupported_fairy_voice_profile")


def clean_breeze(samples, rate):
    import numpy as np
    from scipy.ndimage import gaussian_filter1d
    from scipy.signal import butter, istft, sosfiltfilt, stft

    if len(samples) < 600:
        return samples
    filtered = sosfiltfilt(butter(3, 65, fs=rate, btype="highpass", output="sos"), samples)
    freq, times, spectrum = stft(filtered, fs=rate, nperseg=600, noverlap=450)
    rms = np.sqrt(np.maximum(0, gaussian_filter1d(filtered**2, rate * .009)))
    envelope = 20 * np.log10(np.maximum(1e-9, np.interp(times, np.arange(len(rms)) / rate, rms)))
    voiced = np.clip((envelope + 54) / 24, 0, 1)
    voiced = voiced**2 * (3 - 2 * voiced)
    shelf = np.interp(freq, [0, 4300, 6200, 8000, rate / 2], [0, 0, .33, 1, 1])
    gain = -7 * (1 - voiced) - shelf[:, None] * (5 + 4 * (1 - voiced))
    _, out = istft(spectrum * 10**(gain / 20), fs=rate, nperseg=600, noverlap=450)
    return out[:len(samples)] * 10**(-2 / 20)


def main():
    import numpy as np
    from mlx_audio.tts.utils import load_model
    from scipy.signal import resample_poly

    root = Path(sys.argv[2])
    stream = socket.socket(fileno=int(sys.argv[1]))
    profile = sys.argv[3]
    model_path, reference = voice_paths(root, profile)
    model = load_model(str(model_path))
    transcript = reference.with_suffix(".txt").read_text().strip()
    divisor = math.gcd(model.sample_rate, 22050)
    while True:
        try:
            length, = struct.unpack("!I", read_exact(stream, 4))
            text = read_exact(stream, length).decode()
        except EOFError:
            break
        out = io.BytesIO()
        with wave.open(out, "wb") as wav:
            wav.setparams((1, 2, 22050, 0, "NONE", ""))
            options = dict(lang_code="chinese", stream=True, streaming_interval=.32)
            if profile == BREEZE_PROFILE:
                options = dict(voice="S0", seed=1732, temperature=.68, stream=False, split_pattern=None)
            for chunk in model.generate(text=text, ref_audio=str(reference), ref_text=transcript,
                                        max_tokens=min(2048, max(100, len(text) * 8 + 32)), **options):
                samples = np.asarray(chunk.audio).reshape(-1)
                if profile == BREEZE_PROFILE:
                    samples = clean_breeze(samples, model.sample_rate)
                if model.sample_rate != 22050:
                    samples = resample_poly(samples, 22050 // divisor, model.sample_rate // divisor)
                wav.writeframes((np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())
                if out.tell() > 8_000_000:
                    raise ValueError("speech_too_large")
        audio = out.getvalue()
        stream.sendall(struct.pack("!I", len(audio)) + audio)


if __name__ == "__main__":
    main()
