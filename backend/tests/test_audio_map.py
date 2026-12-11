"""The audio map of an analysed recording: levels, voices, sounds and a summary, from the analysis."""

import base64
import json

import numpy as np
import soundfile as sf

from emotion_clips.db import Source, session_scope
from emotion_clips.services.moments import cache_dir
from helpers import make_wav
from test_moments import api  # noqa: F401  (fixture)

SR = 16000


def analysed(api, tmp_path):  # noqa: F811
    """A 20 s recording with what an analysis leaves: two voices over 0-10 s (overlapping 5-6 s),
    laughter at 12-14 s, quiet noise after 10 s and 0.5 s at full scale at 2 s."""
    wav = make_wav(tmp_path / "talk.wav", seconds=20).read_bytes()
    response = api.post("/api/v1/sources", files={"file": ("talk.wav", wav)}, data={"permission": "true"})
    source_id = response.json()["source"]["id"]
    rng = np.random.default_rng(1)
    y = rng.standard_normal(20 * SR).astype(np.float32) * 0.001  # about -60 dBFS
    t = np.arange(10 * SR) / SR
    y[: 10 * SR] += (0.1 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)  # speech, about -23 dBFS
    y[2 * SR : int(2.5 * SR)] = 1.0
    with session_scope() as s:
        folder = cache_dir(s.get_one(Source, source_id))
    folder.mkdir(parents=True, exist_ok=True)
    sf.write(folder / "audio16k.wav", y, SR)
    laugh = np.zeros(20 * 100, dtype=np.float32)
    laugh[1200:1400] = 0.5
    np.save(folder / "laugh.npy", laugh)
    np.save(folder / "music.npy", np.zeros(20 * 100, dtype=np.float32))
    (folder / "split-turns-x-auto.json").write_text(json.dumps([[0, 6, "A"], [5, 10, "B"]]))
    return source_id


def test_the_map_of_an_analysed_recording(api, tmp_path):  # noqa: F811
    wav = make_wav(tmp_path / "raw.wav", seconds=2).read_bytes()
    raw = api.post("/api/v1/sources", files={"file": ("raw.wav", wav)}, data={"permission": "true"})
    response = api.get(f"/api/v1/sources/{raw.json()['source']['id']}/audio-map")
    assert response.status_code >= 400 and "Analyse" in response.text

    source_id = analysed(api, tmp_path)
    m = api.get(f"/api/v1/sources/{source_id}/audio-map", params={"bins": 200}).json()
    s = m["summary"]
    assert m["duration_s"] == 20 and len(m["levels"]["peak"]) == 200 == len(m["sounds"][0]["values"])
    assert [v["name"] for v in m["voices"]] == ["Voice 1", "Voice 2"]
    assert m["overlaps"] == [{"start_s": 5, "end_s": 6}]
    assert (s["speech"], s["overlap"], s["laugh"], s["music"]) == (0.5, 0.05, 0.1, 0.0)
    assert 0.45 <= s["clipped_s"] <= 0.5
    assert -26 < s["speech_db"] < -20 and -65 < s["noise_floor_db"] < -55 and s["snr_db"] > 30
    assert {k: round(v) for k, v in s["voice_seconds"].items()} == {"A": 6, "B": 5}
    spectrum = m["levels"]["spectrum"]
    assert len(base64.b64decode(spectrum["data"])) == 200 * len(spectrum["bands_hz"])
    # the 220 Hz tone: the loudest band while it plays, and gone after 10 s
    values = np.frombuffer(base64.b64decode(spectrum["data"]), dtype=np.uint8).reshape(200, -1)
    loudest = int(values[50].argmax())
    assert spectrum["bands_hz"][loudest] <= 220 < spectrum["bands_hz"][loudest + 1]
    assert values[150, loudest] < values[50, loudest] - 50

    # a stretch of it
    w = api.get(f"/api/v1/sources/{source_id}/audio-map", params={"start_s": 11, "end_s": 15}).json()
    assert (w["start_s"], w["end_s"], w["summary"]["speech"], w["turns"]) == (11, 15, 0.0, [])
    assert w["summary"]["laugh"] == 0.5

    audio = api.get(f"/api/v1/sources/{source_id}/audio", headers={"Range": "bytes=0-99"})
    assert audio.status_code == 206 and audio.content.startswith(b"RIFF")
    assert api.get(f"/api/v1/sources/{source_id}/audio-map?tenant=demo").status_code == 404
    assert api.get(f"/api/v1/sources/{source_id}/audio?tenant=demo").status_code == 404
