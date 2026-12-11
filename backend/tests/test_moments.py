"""Moments: candidates from scores, answers, snippets, and the scan and build jobs (queued, with
the models replaced by fixed scores)."""

import numpy as np
import pytest
from sqlalchemy import select

from emotion_clips.api.moments import get_enqueue
from emotion_clips.core.settings import get_settings
from emotion_clips.db import Moment, Run, session_scope
from emotion_clips.pipeline.detect import SED_FPS, candidates
from emotion_clips.services import moments as svc
from test_api_review import MK, VIEWER
from test_package import built


def scores(seconds=70, bumps=()):
    """A laughter score track: near zero, with (time, height, length) bumps."""
    p = np.full(seconds * SED_FPS, 0.002, dtype=np.float32)
    for t, h, n in bumps:
        p[int(t * SED_FPS) : int((t + n) * SED_FPS)] = h
    return p


def test_candidates_take_regions_then_the_strongest_peaks_below_the_threshold():
    p = scores(bumps=[(5, 0.2, 0.6), (20, 0.05, 0.3), (22, 0.04, 0.3), (40, 0.03, 0.3)])
    found = candidates(p, threshold=0.07, min_dur=0.1, limit=3)
    assert [round(c["peak"], 2) for c in found] == [0.2, 0.05, 0.03]  # 22 s is within 5 s of 20 s
    assert [c["below_threshold"] for c in found] == [False, True, True]
    assert found[0]["start"] == pytest.approx(5.0, abs=0.05)
    assert candidates(scores(), 0.07, 0.1) == []  # silence: nothing worth a listen


@pytest.fixture
def api(client, url, monkeypatch):
    """The API with a recorder in place of the queue, and jobs on the test database."""
    monkeypatch.setenv("EMOTION_CLIPS_DB", url)
    get_settings.cache_clear()
    sent = []
    client.app.dependency_overrides[get_enqueue] = lambda: lambda kind, run_id: sent.append((kind, run_id))
    client.sent = sent
    return client


def test_scan_answer_listen_and_build(api, url, tmp_path, monkeypatch):
    built(url, tmp_path)  # talk.wav with clips cut at the marked moments 13.3 s and 41.5 s
    with session_scope(url) as s:
        src_id = s.scalar(select(Moment.source_id))
    api.put(f"/api/v1/sources/{src_id}/rights", json={"status": "approved", "evidence_ref": "synthetic-test"})
    page = api.get(f"/api/v1/sources/{src_id}/moments").json()
    assert [m["at_s"] for m in page["moments"]] == [13.3, 41.5]
    assert all(m["clips"] for m in page["moments"]) and page["to_build"] == 0

    # scan: queued, then run by the "worker" with fixed scores instead of the model
    r = api.post(f"/api/v1/sources/{src_id}/scan", headers=MK)
    assert r.status_code == 202 and r.json()["status"] == "queued"
    assert api.post(f"/api/v1/sources/{src_id}/scan").status_code == 409  # one job at a time
    ((kind, run_id),) = api.sent
    assert kind == "find"
    probs = {
        "laugh": scores(bumps=[(13.2, 0.3, 0.5), (24, 0.2, 0.6), (30, 0.04, 0.3), (55, 0.02, 0.3)]),
        "music": scores(),
        "crowd": scores(),
    }
    monkeypatch.setattr(svc, "_scores", lambda src, report: probs)
    import emotion_clips.worker.tasks as tasks

    monkeypatch.setattr(tasks, "enqueue", lambda kind, rid: api.sent.append((kind, rid)))
    svc.run_scan(run_id)
    page = api.get(f"/api/v1/sources/{src_id}/moments").json()
    assert [round(m["at_s"]) for m in page["moments"]] == [13, 24, 30, 42, 55]  # 13.2 s is the 13.3 s laugh
    scan = next(r for r in page["runs"] if r["kind"] == "find")
    assert scan == {**scan, "status": "done", "found": 4, "added": 3}

    # the clear one (above the threshold) is a Yes by itself and its clip build is queued at once;
    # the quieter ones wait for anyone who wants to listen
    clear = page["moments"][1]
    assert (clear["decision"], clear["decided_by"], clear["below_threshold"]) == ("accepted", "auto", False)
    assert page["runs"][0]["kind"] == "build" and api.sent[-1] == ("build", page["runs"][0]["id"])
    with session_scope(url) as s:
        auto_run = s.get(Run, page["runs"][0]["id"])
        assert auto_run.params["moments"] == [pytest.approx(clear["start_s"])]
        # the build records the times it was given as marks: an app decision stays as it was
        from emotion_clips.db.ingest import record_marks
        from emotion_clips.db.repo import finish_run

        m = s.get(Moment, clear["id"])
        record_marks(s, m.source, {m.anchor_ms / 1000: True}, reviewer="someone-at-the-terminal")
        assert (m.decided_by, m.reviewer) == ("auto", None)
        finish_run(auto_run)  # as if the worker built it (no clip: it stays in to_build below)
        s.delete(s.get(Moment, clear["id"]))  # keep the rest of this test about the quiet ones
    new = page["moments"][2]
    assert new["decision"] == "pending" and new["below_threshold"] and new["decided_by"] is None

    # answers: viewers can't, writers can, and an answer can be undone
    assert (
        api.put(f"/api/v1/moments/{new['id']}", json={"decision": "accepted"}, headers=VIEWER).status_code
        == 403
    )
    m = api.put(f"/api/v1/moments/{new['id']}", json={"decision": "accepted"}, headers=MK).json()
    assert m["decision"] == "accepted" and m["reviewer"] == "rev-mk"
    no = page["moments"][3]["id"]
    assert api.put(f"/api/v1/moments/{no}", json={"decision": "rejected"}).json()["decision"] == "rejected"
    assert api.put(f"/api/v1/moments/{no}", json={"decision": "pending"}).json()["reviewer"] is None

    # listen: the moment with 4 s either side, as a WAV (from the original: no score cache here)
    audio = api.get(f"/api/v1/moments/{new['id']}/audio")
    assert audio.status_code == 200 and audio.content[:4] == b"RIFF"

    # build: only the yes answer without a clip, at its anchor (the build finds the peak from it)
    r = api.post(f"/api/v1/sources/{src_id}/build", headers=MK)
    assert r.status_code == 202 and api.sent[-1] == ("build", r.json()["id"])
    with session_scope(url) as s:
        run = s.get(Run, r.json()["id"])
        assert run.params["moments"] == [pytest.approx(new["start_s"])]
    assert api.get(f"/api/v1/sources/{src_id}/moments").json()["runs"][0]["status"] == "queued"


def test_nothing_to_build_and_no_queue(api, url, tmp_path):
    built(url, tmp_path)
    with session_scope(url) as s:
        src_id = s.scalar(select(Moment.source_id))
    api.put(f"/api/v1/sources/{src_id}/rights", json={"status": "approved", "evidence_ref": "synthetic-test"})
    r = api.post(f"/api/v1/sources/{src_id}/build")
    assert r.status_code == 422 and "no new yes answers" in r.json()["detail"]

    def down(kind, run_id):
        raise ConnectionError("redis down")

    api.app.dependency_overrides[get_enqueue] = lambda: down
    r = api.post(f"/api/v1/sources/{src_id}/scan")
    assert r.status_code == 503 and "docker compose up -d redis" in r.json()["detail"]
    page = api.get(f"/api/v1/sources/{src_id}/moments").json()
    assert [run["status"] for run in page["runs"]] == ["failed"]  # nothing left queued forever
    assert api.get("/api/v1/sources/999/moments").status_code == 404


def test_a_build_started_by_the_app_keeps_its_moments(url, tmp_path, monkeypatch):
    """The CLI's own (empty) --moments must not wipe the times the app queued, or a build the
    queue hands out again after a worker restart has nothing to build."""
    from emotion_clips.cli import DBHook, parse_args
    from emotion_clips.db.repo import add_source, start_run
    from helpers import make_wav

    monkeypatch.setenv("EMOTION_CLIPS_DB", url)
    get_settings.cache_clear()
    wav = make_wav(tmp_path / "talk.wav", seconds=3)
    with session_scope(url) as s:
        src, _ = add_source(s, wav, "default", tenant="littra")
        src.rights_status = "approved"
        run = start_run(s, "build", src)
        run.params = {"moments": [1.5], "category": "laugh"}
        run_id = run.id
    # as the app's build runs it: with the scan's saved scores (a path, stored as text)
    args = parse_args(["--input", str(wav), "--run-id", str(run_id), "--saved-scores", str(tmp_path)])
    DBHook(args).begin(wav, None)
    with session_scope(url) as s:
        params = s.get(Run, run_id).params
    assert params["moments"] == [1.5] and "asr" in params  # the app's kept, the CLI's added
    assert params["saved_scores"] == str(tmp_path)


def test_a_job_whose_worker_went_quiet_can_be_started_again(api, url, tmp_path):
    """A running job stamps its run every 30 s; one silent for minutes lost its worker (a restart)
    and must not block starting it again, which carries on from the saved work."""
    from datetime import UTC, datetime, timedelta

    from emotion_clips.db import Run

    built(url, tmp_path)
    with session_scope(url) as s:
        src_id = s.scalar(select(Moment.source_id))
    api.put(f"/api/v1/sources/{src_id}/rights", json={"status": "approved", "evidence_ref": "synthetic-test"})
    first = api.post(f"/api/v1/sources/{src_id}/scan", headers=MK).json()["id"]

    def beat(minutes_ago):
        with session_scope(url) as s:
            run = s.get(Run, first)
            run.status = "running"
            at = datetime.now(UTC) - timedelta(minutes=minutes_ago)
            run.progress = {"step": "finding who speaks", "pct": 30, "at": at.isoformat()}

    beat(0.5)
    assert api.post(f"/api/v1/sources/{src_id}/scan", headers=MK).status_code == 409  # alive
    beat(10)
    again = api.post(f"/api/v1/sources/{src_id}/scan", headers=MK)
    assert again.status_code == 202 and again.json()["id"] != first
    with session_scope(url) as s:
        old = s.get(Run, first)
        assert old.status == "failed" and old.error.startswith("interrupted")
