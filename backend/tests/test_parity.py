"""The ported functions must behave exactly like the prototype's (prototype/ folder).
Skipped once the prototype copy is removed."""

import random
import sys
from pathlib import Path

import numpy as np
import pytest

PROTO = Path(__file__).resolve().parents[2] / "prototype"
pytestmark = pytest.mark.skipif(not (PROTO / "laugh_speakers.py").exists(), reason="prototype/ not present")


@pytest.fixture(scope="module")
def old():
    sys.path.insert(0, str(PROTO))
    import laugh_speakers

    return laugh_speakers


def test_detection_and_marks_match(old):
    from emotion_clips.pipeline.detect import detect_laughs, laughs_at

    rng = np.random.default_rng(0)
    for _ in range(20):
        p = (rng.random(3000) ** 6).astype(np.float32)
        assert detect_laughs(p, 0.08, 0.1, 0.3) == old.detect_laughs(p, 0.08, 0.1, 0.3)
        marks = sorted(rng.uniform(0, 30, 4).round(2).tolist())
        assert laughs_at(p, marks, 30.0) == old.laughs_at(p, marks, 30.0)


def test_attribution_and_tags_match(old):
    from emotion_clips.pipeline.speakers import attribute_laughs, other_speech
    from emotion_clips.pipeline.text import tag_detailed, tag_words

    random.seed(1)
    for _ in range(50):
        turns, t = [], 0.0
        for _ in range(8):
            d = random.uniform(0.3, 4)
            turns.append({"start": t, "end": t + d, "speaker": random.choice("ABC")})
            t += d * random.uniform(0.5, 1.2)
        laughs = [
            {"start": (s := random.uniform(0, t)), "end": s + random.uniform(0.1, 1.5)} for _ in range(3)
        ]
        a, b = [dict(x) for x in laughs], [dict(x) for x in laughs]
        attribute_laughs(a, turns)
        old.attribute_laughs(b, turns)
        assert a == b
        assert other_speech(turns, "A", 1, 5) == old.other_speech(turns, "A", 1, 5)
        words = [{"start": i * 0.5, "end": i * 0.5 + 0.4, "word": f"w{i}"} for i in range(10)]
        regs = [{"start": random.uniform(0, 5), "end": 0} for _ in range(2)]
        for r in regs:
            r["end"] = r["start"] + random.uniform(0.1, 1)
        assert tag_words(words, regs) == old.tag_words(words, regs)
        assert tag_detailed(words, regs) == old.tag_detailed(words, regs)
