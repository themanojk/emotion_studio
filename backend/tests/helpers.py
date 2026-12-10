import wave

import numpy as np


def make_wav(path, seconds=2.0, sr=16000, seed=0, channels=1):
    """Noise as 16-bit PCM WAV (stereo channels differ, so a downmix is visible)."""
    n = int(seconds * sr)
    rng = np.random.default_rng(seed)
    y = (rng.standard_normal((n, channels)) * 3000).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(y.tobytes())
    return path


def clip_fields(**over):
    """The required columns of a Clip, for tests that insert rows directly."""
    d = dict(
        uid="source-000000000000-speakerturn-0000000-0001000",
        seq=1,
        start_s=0.0,
        end_s=1.0,
        duration_s=1.0,
        wav_path="x.wav",
        wav_sha256="0" * 64,
        wav_sample_rate=24000,
        wav_channels=1,
        wav_bit_depth=16,
    )
    d.update(over)
    return d
