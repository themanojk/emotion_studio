"""Analyse first: who speaks when and the sound scores are worked out once per recording, saved,
and reused by finding laughs (who laughs), building clips and splitting by speaker."""

import numpy as np
import pytest

from emotion_clips.core.categories import event_categories
from emotion_clips.db import Source, session_scope
from emotion_clips.services import analysis, jobs
from emotion_clips.services import moments as svc
from test_api_review import MK
from test_jobs import source  # noqa: F401  (fixture)
from test_moments import api  # noqa: F401  (fixture)

# talk.wav (the fixture) is about 60 s: voice A talks most, B answers
TURNS = [(0.0, 30.0, "SPEAKER_00"), (30.0, 40.0, "SPEAKER_01"), (40.0, 60.0, "SPEAKER_00")]


@pytest.fixture
def models(monkeypatch):
    """A diarizer and a sound scorer that count their calls instead of running models."""
    calls = {"diarize": 0, "score": 0}

    def diarizer(*a, **k):
        def run(y16, num_speakers=None, progress=None):
            calls["diarize"] += 1
            if progress:
                progress("segmentation", 1, 1)
                progress("embeddings", 1, 1)
            return TURNS

        return run

    def scores(src, report):
        calls["score"] += 1
        report("reading the audio", 2)
        d = svc.cache_dir(src)
        d.mkdir(parents=True, exist_ok=True)
        probs = {
            n: np.zeros(600, dtype=np.float32)
            for n in [c.name for c in event_categories()] + ["music", "crowd"]
        }
        for n, p in probs.items():
            np.save(d / f"{n}.npy", p)
        return probs

    import emotion_clips.pipeline.speakers as speakers

    monkeypatch.setattr(speakers, "build_diarizer", diarizer)
    monkeypatch.setattr(speakers, "SpeakerEmbedder", lambda device: None)
    monkeypatch.setattr(analysis, "_scores", scores)
    return calls


def test_analyse_once_then_reuse(api, url, source, models, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("EMOTION_CLIPS_DATA", str(tmp_path / "data"))
    from emotion_clips.core.settings import get_settings

    get_settings.cache_clear()
    (ok,) = api.post(
        "/api/v1/sources/process", json={"source_ids": [source], "job": "analyse"}, headers=MK
    ).json()
    run = ok["run"]
    assert run["kind"] == "analyse" and [s["key"] for s in run["stages"]] == [
        "audio",
        "speakers",
        "sounds",
        "save",
    ]
    assert api.sent[-1][0] == "analyse"
    with session_scope(url) as s:  # an analysis waits on the speakers worker, not behind scans
        assert jobs.queue_positions(s)[run["id"]] == 0

    analysis.run_analysis(run["id"])
    done = api.get("/api/v1/runs", params={"source": source}).json()[0]["runs"][0]
    assert done["status"] == "done", done["error"]
    assert all(s["ended_at"] for s in done["stages"])
    assert models == {"diarize": 1, "score": 1}

    page = api.get(f"/api/v1/sources/{source}/moments").json()
    assert page["analysed"] and page["voices"] == 2
    # the fixture's marked moments (13.3 s, 41.5 s): voice 1 talks there; a suggestion only
    assert [m["voice"] for m in page["moments"]] == [1, 1]

    # again: who speaks is read back, not worked out again
    (again,) = api.post(
        "/api/v1/sources/process", json={"source_ids": [source], "job": "analyse"}, headers=MK
    ).json()
    analysis.run_analysis(again["run"]["id"])
    assert models["diarize"] == 1

    # a build is handed the saved turns, so it doesn't find who speaks again
    seen = {}
    import emotion_clips.cli as cli

    monkeypatch.setattr(cli, "build_main", lambda argv: seen.setdefault("argv", argv))
    with session_scope(url) as s:
        src = s.get_one(Source, source)
        r = svc.start_run(s, "build", src, {"moments": [13.3]})
        r.status, r.progress = "queued", {"step": "waiting", "pct": 0}
        s.flush()
        rid = r.id
    svc.run_build(rid)
    argv = seen["argv"]
    assert argv[argv.index("--saved-turns") + 1].endswith(".json")


def test_who_laughed_is_the_voice_making_the_sound():
    turns = [(0.0, 10.0, "A"), (10.0, 12.0, "B"), (12.0, 30.0, "A")]
    got = analysis.who_laughed(turns, [(5.0, 6.0), (10.2, 11.8)])
    assert [g["voice"] for g in got] == [1, 2]  # A talks most: voice 1
    assert all(0 < g["confidence"] <= 1 for g in got)
