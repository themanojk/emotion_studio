"""A Library recording analysed on a rented GPU: one job in the Library with the GPU's own steps,
cancellable there, and its result brought in as a local analysis would save it. No paid compute:
the provider and the bucket are stand-ins."""

import json

import pytest

from emotion_clips.core.remote_contract import JobSpec
from emotion_clips.db import Run, Source, session_scope
from emotion_clips.db.models import RemoteMediaJob
from emotion_clips.services import analysis
from emotion_clips.services import remote_jobs as jobs
from emotion_clips.services import remote_library as lib
from test_api_review import A1, MK
from test_jobs import source  # noqa: F401  (fixture)
from test_moments import api  # noqa: F401  (fixture)
from test_remote_jobs import MemoryStore, Pods, configured, tick  # noqa: F401  (fixture)

GS = "gs://voice-emotion/system_upload/tenants/1/projects/1/raw/talk.wav"


@pytest.fixture
def remote(api, url, source, configured, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setenv("EMOTION_CLIPS_DATA", str(tmp_path / "data"))
    from emotion_clips.core.settings import get_settings

    get_settings.cache_clear()
    with session_scope(url) as s:
        s.get_one(Source, source).path = GS  # Library uploads live in the bucket
    store = MemoryStore()
    monkeypatch.setattr(jobs, "RemoteStorage", lambda: store)
    return store


def _job(url, run_id):
    with session_scope(url) as s:
        run = s.get_one(Run, run_id)
        job = s.get_one(RemoteMediaJob, run.params["remote_job"])
        s.expunge_all()
        return job


def _sync(url, run_id, store):
    with session_scope(url) as s:
        job = s.get_one(RemoteMediaJob, s.get_one(Run, run_id).params["remote_job"])
        lib.sync(s, job, store)


def _steps(store, job, names, start="2026-12-11T05:00:00+00:00"):
    """The pod reports its steps (bootstrap, then the analysis)."""
    spec = JobSpec.model_validate(job.spec)
    root = jobs.stage_root(spec, "gpu", job.state["gpu"])
    steps = [{"name": n, "started_at": start.replace(":00:00", f":{i:02d}:00")} for i, n in enumerate(names)]
    store.put_json(root + "/progress.json", {"step": names[-1], "steps": steps})
    return root


def test_a_gpu_analysis_shows_its_steps_and_comes_back(api, url, source, remote):  # noqa: F811
    store, pods = remote, Pods()
    r = api.post(
        "/api/v1/sources/process", json={"source_ids": [source], "job": "analyse", "where": "gpu"}, headers=MK
    )
    (item,) = r.json()
    assert item["error"] is None, item
    run = item["run"]
    assert run["where"] == "gpu" and run["status"] == "queued" and not api.sent  # no local worker
    assert [s["label"] for s in run["stages"]][:3] == [
        "Waiting for a GPU",
        "Starting the GPU machine",
        "Installing the software on it",
    ]
    job = _job(url, run["id"])
    assert job.status == "queued" and job.state["only"] == "gpu"

    job = tick(url, job.id, store, pods)  # a GPU machine is started
    root = _steps(
        store,
        job,
        [
            "Installing system dependencies",
            "Downloading source",
            "Loading speaker model",
            "Speaker analysis: embeddings",
        ],
    )
    tick(url, job.id, store, pods)
    _sync(url, run["id"], store)
    page = api.get("/api/v1/runs", params={"source": source}).json()[0]["runs"][0]
    assert page["status"] == "running" and page["step"].startswith("Finding who speaks when")
    states = {s["key"]: bool(s["started_at"]) for s in page["stages"]}
    assert states["install"] and states["download"] and states["speakers"] and not states["sounds"]
    assert any(line["text"] == "Installing system dependencies" for line in page["log"])

    # the GPU finishes: an analysis of two voices, verified, then the machine is removed
    analysis_doc = {
        "schema_version": 1,
        "job_id": job.id,
        "source": job.spec["source"],
        "source_sha256": "0" * 64,
        "duration_ms": 60000,
        "turns": [
            {"start_ms": 0, "end_ms": 30000, "speaker": "A"},
            {"start_ms": 30000, "end_ms": 40000, "speaker": "B"},
            {"start_ms": 40000, "end_ms": 60000, "speaker": "A"},
        ],
        "single_speaker": [],
        "events": [],
        "versions": {},
    }
    art = store.put_json(root + "/analysis.json", analysis_doc)
    store.put_json(
        root + "/done.json",
        {
            "schema_version": 1,
            "job_id": job.id,
            "stage": "gpu",
            "artifacts": [art.model_dump()],
            "elapsed_seconds": 9,
        },
    )
    for _ in range(3):
        job = tick(url, job.id, store, pods)
    assert job.status == "completed" and "cpu" not in job.state  # an analysis has no CPU stage
    _sync(url, run["id"], store)
    done = api.get("/api/v1/runs", params={"source": source}).json()[0]["runs"][0]
    assert done["status"] == "done", done["error"]
    assert done["log"][-1]["text"].startswith("Done: 3 speaker turns")
    assert all(s["started_at"] for s in done["stages"] if s["key"] in ("remove", "import"))
    with session_scope(url) as s:
        turns = analysis.saved_turns(s.get_one(Source, source))
    assert turns and json.loads(json.dumps(turns))[1] == [30.0, 40.0, "B"]


def test_cancel_in_the_library_stops_the_gpu(api, url, source, remote):  # noqa: F811
    store, pods = remote, Pods()
    (item,) = api.post(
        "/api/v1/sources/process", json={"source_ids": [source], "job": "analyse", "where": "gpu"}, headers=MK
    ).json()
    job = tick(url, _job(url, item["run"]["id"]).id, store, pods)
    assert pods.pods
    assert api.post(f"/api/v1/runs/{item['run']['id']}/cancel", headers=MK).status_code == 200
    _sync(url, item["run"]["id"], store)
    assert tick(url, job.id, store, pods).status in ("cancelling", "cancelled")
    assert pods.deleted  # the machine is removed


def test_only_analysis_runs_on_a_gpu_and_it_costs_money(api, url, source, remote):  # noqa: F811
    r = api.post(
        "/api/v1/sources/process", json={"source_ids": [source], "job": "split", "where": "gpu"}, headers=MK
    )
    assert r.status_code == 422 and "Only Analyse audio" in r.text
    r = api.post(
        "/api/v1/sources/process",
        json={"source_ids": [source], "job": "analyse", "where": "gpu"},
        headers=A1,
    )
    assert "only an owner or admin" in r.json()[0]["error"]
