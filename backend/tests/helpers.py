import wave

import numpy as np


def make_wav(path, seconds=2.0, sr=16000, seed=0):
    y = (np.random.default_rng(seed).standard_normal(int(seconds * sr)) * 3000).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(y.tobytes())
    return path
