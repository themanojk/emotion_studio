import numpy as np

from emotion_clips.pipeline.audio import hhmmss, parse_time
from emotion_clips.pipeline.detect import SED_FPS, detect_laughs, laughs_at
from emotion_clips.pipeline.speakers import attribute_laughs, other_speech
from emotion_clips.pipeline.text import is_hindi, tag_detailed, tag_words


def test_times():
    assert parse_time("17:09") == 1029 and parse_time("0:17:09") == 1029 and parse_time("12.5") == 12.5
    assert hhmmss(3725.9) == "1:02:05"


def _prob(seconds, spans):
    p = np.zeros(int(seconds * SED_FPS), dtype=np.float32)
    for a, b, v in spans:
        p[int(a * SED_FPS) : int(b * SED_FPS)] = v
    return p


def test_short_chuckle_survives_light_smoothing():
    p = _prob(10, [(2.0, 2.15, 0.12), (6.0, 7.0, 0.4)])
    regs = detect_laughs(p, 0.08, 0.1, 0.3)
    # a 0.15 s chuckle is still found (the old 9-frame median filter erased it)
    assert len(regs) == 2
    assert abs(regs[0]["start"] - 2.0) <= 0.02 and abs(regs[0]["end"] - 2.15) <= 0.02
    assert regs[0]["peak"] == 0.12


def test_marked_moment_grows_around_peak():
    p = _prob(10, [(4.0, 4.6, 0.3), (4.2, 4.3, 0.6)])
    [r] = laughs_at(p, [4.0], 10.0)
    assert abs(r["start"] - 4.0) <= 0.02 and abs(r["end"] - 4.6) <= 0.02
    assert r["peak"] == 0.6 and r["source"] == "marked"


def test_owner_is_who_fills_the_turn():
    turns = [{"start": 0, "end": 20, "speaker": "A"}, {"start": 10, "end": 11, "speaker": "B"}]
    laughs = [{"start": 10.1, "end": 10.9}]
    attribute_laughs(laughs, turns)
    assert laughs[0]["owner"] == "B"
    assert abs(other_speech(turns, "A", 9, 13) - 0.25) < 1e-6


def test_tags():
    words = [
        {"start": 0.0, "end": 0.4, "word": "हाँ"},
        {"start": 0.5, "end": 0.9, "word": "ठीक"},
        {"start": 1.0, "end": 1.3, "word": "है"},
        {"start": 2.5, "end": 2.9, "word": "चलो"},
    ]
    gap = [{"start": 1.6, "end": 2.2}]
    assert tag_words(words, gap) == "हाँ ठीक है <laugh> चलो"
    over = [{"start": 0.45, "end": 1.35}]
    assert tag_detailed(words, over) == "हाँ <laughing> ठीक है </laughing> चलो"
    assert is_hindi("हाँ ठीक है") and not is_hindi("okay fine")


def test_hf_token_prefers_flag_then_settings_then_environment(monkeypatch):
    from types import SimpleNamespace

    from emotion_clips.core.settings import get_settings
    from emotion_clips.pipeline import speakers

    monkeypatch.setenv("HF_TOKEN", "from-env")
    monkeypatch.setenv("EMOTION_CLIPS_HF_TOKEN", "from-settings")
    get_settings.cache_clear()
    try:
        assert speakers.hf_token(SimpleNamespace(hf_token="from-flag")) == "from-flag"
        assert speakers.hf_token(SimpleNamespace(hf_token=None)) == "from-settings"
        monkeypatch.delenv("EMOTION_CLIPS_HF_TOKEN")
        monkeypatch.setattr(get_settings(), "hf_token", None)
        assert speakers.hf_token(SimpleNamespace(hf_token=None)) == "from-env"
    finally:
        get_settings.cache_clear()


def test_build_diarizer_passes_the_settings_token(monkeypatch):
    from types import SimpleNamespace

    from emotion_clips.core.settings import get_settings
    from emotion_clips.pipeline import speakers

    seen = {}

    class FakePyannote:
        def __init__(self, model, token, device):
            seen["token"] = token

    monkeypatch.setattr(speakers, "PyannoteDiarizer", FakePyannote)
    monkeypatch.setenv("HF_TOKEN", "from-env")
    monkeypatch.setenv("EMOTION_CLIPS_HF_TOKEN", "from-settings")
    get_settings.cache_clear()
    try:
        args = SimpleNamespace(
            hf_token=None, diarizer="pyannote", diarization_model="m", speaker_threshold=0.5
        )
        assert isinstance(speakers.build_diarizer(args, None, "cpu"), FakePyannote)
        assert seen["token"] == "from-settings"
    finally:
        get_settings.cache_clear()
