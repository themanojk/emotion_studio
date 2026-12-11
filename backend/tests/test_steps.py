"""A job's steps: listed up front, timed, moving forward only, skipped when not needed."""

from datetime import UTC, datetime, timedelta

import numpy as np
from sqlalchemy import select

from emotion_clips.db import Moment, session_scope
from emotion_clips.services import moments as svc
from emotion_clips.services.steps import Tracker, build_pct
from test_api_review import MK
from test_moments import api, scores  # noqa: F401  (fixture)
from test_package import built

T0 = datetime(2026, 12, 11, tzinfo=UTC)


def at(s):
    return T0 + timedelta(seconds=s)


def test_steps_move_forward_and_are_timed():
    t = Tracker("split")
    assert [s["label"] for s in t.out()][:2] == ["Analysing the audio: who speaks when", "Finding laughs"]
    t.see("reading the audio", at(0))
    t.see("who speaks: using the saved result", at(5))  # the same step
    t.see("laughter: using cached scores", at(30))
    t.see("reading the audio", at(31))  # an earlier step's words (the laughter scorer's): still laughs
    t.see("transcribing and cutting: 5 of 100 stretches", at(65))  # no recogniser load reported
    t.finish(at(125))
    out = {s["key"]: s for s in t.out()}
    assert (out["analyse"]["started_at"], out["analyse"]["ended_at"]) == (
        at(0).isoformat(),
        at(30).isoformat(),
    )
    assert out["laugh"]["ended_at"] == at(65).isoformat()
    assert out["asr"]["skipped"] and not out["approve"]["skipped"]  # approve: not reached
    assert out["transcribe"]["ended_at"] == at(125).isoformat()


def test_a_build_reports_a_share_of_its_work():
    """Finding who speaks is 5-60% of a build: a part's start is not its end (it said "116 of
    116 min" and 60% the moment the only part began)."""
    from emotion_clips.pipeline.speakers import diarization_pct

    steps = (
        "laughter x.wav",
        "diarization part 1/1: 0% of 116.0 min",
        "diarization part 1/1: 50% of 116.0 min",
    )
    assert [build_pct(s) for s in steps] == [3, 5, 33]
    assert build_pct("diarization part 2/4: 0% of 3.0 min") == 19  # one part of four done
    assert build_pct("clip 34/34 at 1:00") == 99 and build_pct("something else") is None
    assert [diarization_pct("segmentation", 5, 10), diarization_pct("embeddings", 10, 10)] == [15, 99]


def test_a_scan_keeps_its_steps_and_their_times(api, url, tmp_path, monkeypatch):  # noqa: F811
    built(url, tmp_path)
    with session_scope(url) as s:
        src = s.scalar(select(Moment.source_id))
    api.put(f"/api/v1/sources/{src}/rights", json={"status": "approved", "evidence_ref": "synthetic-test"})
    run = api.post(f"/api/v1/sources/{src}/scan", headers=MK).json()
    assert [s["key"] for s in run["stages"]] == ["audio", "model", "listen", "save"]  # listed while queued
    assert not any(s["started_at"] for s in run["stages"])

    def fake(source, report):
        report("listening for laughter: 1 of 1 min", 50)
        return {"laugh": scores(), "music": scores(), "crowd": scores()}

    monkeypatch.setattr(svc, "_scores", fake)
    svc.run_scan(run["id"])
    done = next(r for r in api.get(f"/api/v1/sources/{src}/moments").json()["runs"] if r["id"] == run["id"])
    stages = {s["key"]: s for s in done["stages"]}
    assert stages["audio"]["skipped"] and stages["model"]["skipped"]
    assert stages["listen"]["started_at"] and stages["listen"]["ended_at"]
    assert stages["save"]["ended_at"] and done["pct"] == 100


def test_the_library_says_how_far_each_recording_got(api, url, tmp_path):  # noqa: F811
    built(url, tmp_path)  # clips cut from the command line: processed, with no app job
    (src,) = api.get("/api/v1/sources").json()
    p = src["progress"]
    assert (p["state"], p["job"], p["moments"], p["clips"]) == ("done", None, 2, p["clips"]) and p[
        "clips"
    ] > 0
    api.put(
        f"/api/v1/sources/{src['id']}/rights", json={"status": "approved", "evidence_ref": "synthetic-test"}
    )
    run = api.post(f"/api/v1/sources/{src['id']}/scan", headers=MK).json()
    p = api.get("/api/v1/sources").json()[0]["progress"]
    assert (p["state"], p["job"], p["done"]) == ("queued", "find", [])
    api.post(f"/api/v1/runs/{run['id']}/cancel", headers=MK)
    p = api.get("/api/v1/sources").json()[0]["progress"]
    assert p["state"] == "failed" and p["error"].startswith("cancelled")


def test_a_build_uses_the_scores_its_scan_saved(tmp_path):
    from emotion_clips.pipeline.detect import SED_FPS, SavedScores

    sr, seconds = 16000, 10
    y = np.zeros(sr * seconds, dtype=np.float32)
    made = []

    class Model:
        def frame_probs(self, y, sr, progress=None):
            return {"laugh": np.ones(3)}

    def model():
        made.append(1)
        return Model()

    for name in ("laugh", "music", "crowd"):
        np.save(tmp_path / f"{name}.npy", np.full(seconds * SED_FPS, 0.5, dtype=np.float32))
    probs = SavedScores(tmp_path, model).frame_probs(y, sr)
    assert set(probs) == {"laugh", "music", "crowd"} and made == []  # the model is never loaded
    longer = np.zeros(sr * 60, dtype=np.float32)  # not this recording's scores: ask the model
    assert SavedScores(tmp_path, model).frame_probs(longer, sr)["laugh"].tolist() == [1, 1, 1] and made == [1]
    assert SavedScores(tmp_path / "none", model).frame_probs(y, sr)["laugh"].size == 3


def test_finding_who_speaks_reports_how_far_it_got():
    import logging
    from types import SimpleNamespace

    from emotion_clips.pipeline.speakers import EMB_SR, diarize_around

    class Diarizer:
        reports_progress = True

        def __call__(self, y16, progress=None, **kw):
            for k in range(1, 5):
                progress("embeddings", k, 4)
            return [(0.0, 1.0, "A")]

    args = SimpleNamespace(
        num_speakers=None, min_speakers=None, max_speakers=None, diarize_all=True, diar_context=8
    )
    said = []

    class Keep(logging.Handler):
        def emit(self, record):
            if "diarization part" in record.getMessage():
                said.append(record.getMessage())

    log = logging.getLogger("emotion_clips.pipeline.speakers")
    keep, level = Keep(), log.level
    log.addHandler(keep)
    log.setLevel(logging.INFO)
    try:
        diarize_around(np.zeros(EMB_SR * 60, dtype=np.float32), 60.0, [], {"diarizer": Diarizer()}, args)
    finally:
        log.removeHandler(keep)
        log.setLevel(level)
    assert said == [f"step: diarization part 1/1: {p}% of 1.0 min" for p in (0, 47, 64, 82, 99)]
