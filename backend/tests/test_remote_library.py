"""A Library recording analysed on a rented GPU, or split by speaker on a GPU then a CPU machine:
one job in the Library with the machines' own steps, cancellable there, and its result brought in
as a local analysis or split would save it. No paid compute: the provider and the bucket are
stand-ins."""

import hashlib
import json

import pytest
from sqlalchemy import select

from emotion_clips.core.media import local_media
from emotion_clips.core.remote_contract import JobSpec
from emotion_clips.db import Run, Source, session_scope
from emotion_clips.db.models import Clip, RemoteMediaJob
from emotion_clips.services import analysis
from emotion_clips.services import remote_jobs as jobs
from emotion_clips.services import remote_library as lib
from emotion_clips.services import split as split_service
from test_api_review import A1, MK
from test_jobs import source  # noqa: F401  (fixture)
from test_moments import api  # noqa: F401  (fixture)
from test_remote_jobs import MemoryStore, Pods, configured, tick  # noqa: F401  (fixture)

GS = "gs://voice-emotion/system_upload/tenants/1/projects/1/raw/talk.wav"


class Store(MemoryStore):
    """The bucket stand-in, also holding text files (a clip list is JSON lines)."""

    def put_text(self, uri, text):
        artifact = self.put_json(uri, None)
        data = text.encode()
        artifact = artifact.model_copy(
            update={"size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        )
        self.values[uri], self.files[uri] = text, artifact
        return artifact

    def download(self, artifact, path):
        value = self.values[artifact.uri]
        path.write_text(value if isinstance(value, str) else json.dumps(value))


@pytest.fixture
def remote(api, url, source, configured, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setenv("EMOTION_CLIPS_DATA", str(tmp_path / "data"))
    # a machine of its own per recording; the shared machines: tests/test_remote_lanes.py
    monkeypatch.setenv("EMOTION_CLIPS_REMOTE_SHARED_MACHINES", "false")
    from emotion_clips.core.settings import get_settings

    get_settings.cache_clear()
    with session_scope(url) as s:
        src = s.get_one(Source, source)
        here = local_media(str(src.path))
        src.path = GS  # Library uploads live in the bucket
    store = Store()
    store.here = here  # the recording's audio, as this Mac would fetch it from the bucket
    monkeypatch.setattr(jobs, "RemoteStorage", lambda: store)
    monkeypatch.setattr(lib, "RemoteStorage", lambda: store)
    monkeypatch.setattr(
        split_service, "local_media", lambda value: here if value == GS else local_media(value)
    )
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


def _steps(store, job, names, start="2026-12-11T05:00:00+00:00", stage="gpu"):
    """The pod reports its steps (bootstrap, then the analysis)."""
    spec = JobSpec.model_validate(job.spec)
    root = jobs.stage_root(spec, stage, job.state[stage])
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


def _gpu_done(store, job, root):
    analysis_doc = {
        "schema_version": 1,
        "job_id": job.id,
        "source": job.spec["source"],
        "source_sha256": "0" * 64,
        "duration_ms": 6000,
        "turns": [
            {"start_ms": 0, "end_ms": 3000, "speaker": "A"},
            {"start_ms": 3000, "end_ms": 6000, "speaker": "B"},
        ],
        "single_speaker": [],
        "events": [],
        "versions": {},
    }
    art = store.put_json(root + "/analysis.json", analysis_doc)
    done = {"schema_version": 1, "job_id": job.id, "stage": "gpu", "artifacts": [art.model_dump()]}
    store.put_json(root + "/done.json", {**done, "elapsed_seconds": 9})


def test_a_split_on_rented_machines_brings_its_clips_in(api, url, source, remote):  # noqa: F811
    store, pods = remote, Pods()
    (item,) = api.post(
        "/api/v1/sources/process", json={"source_ids": [source], "job": "split", "where": "gpu"}, headers=MK
    ).json()
    assert item["error"] is None, item
    run = item["run"]
    assert run["kind"] == "split" and run["where"] == "gpu"
    labels = [s["label"] for s in run["stages"]]
    assert "Finding who speaks when" in labels and "Transcribing and cutting into clips" in labels
    assert labels[-1] == "Bringing the clips into the Library"
    job = _job(url, run["id"])
    assert job.state["mode"] == "split" and "only" not in job.state
    settings = store.read_json(f"{job.spec['output_uri']}/library-split.json")
    assert settings["run_id"] == run["id"] and settings["source_id"] == source
    assert settings["names"][0].startswith("Voice 1") and settings["vosk_model"]
    assert set(settings["detect"]) == {"threshold", "min_laugh", "merge_gap"}
    assert settings["threads"] <= 8  # a recogniser of the big model each: more ran out of memory

    job = tick(url, job.id, store, pods)  # the GPU machine
    root = _steps(store, job, ["Installing system dependencies", "Speaker analysis: embeddings"])
    _gpu_done(store, job, root)
    for _ in range(3):
        job = tick(url, job.id, store, pods)
    assert job.state["stage"] == "cpu"  # a split goes on to a CPU machine
    job = tick(url, job.id, store, pods)
    assert "--split" in pods.created[-1]["entrypoint"]  # it makes the Library's clip list
    _steps(
        store,
        job,
        ["Installing system dependencies", "Downloading source", "Transcribing and cutting"],
        "2026-12-11T06:00:00+00:00",
        stage="cpu",
    )
    tick(url, job.id, store, pods)
    _sync(url, run["id"], store)
    page = api.get("/api/v1/runs", params={"source": source}).json()[0]["runs"][0]
    assert page["status"] == "running" and page["step"].startswith("Transcribing and cutting into clips")
    started = {s["key"] for s in page["stages"] if s["started_at"]}
    assert {"speakers", "remove", "cpu_start", "cpu_install", "transcribe"} <= started

    # the CPU machine's clip list: the same rows a split here makes
    rows = [
        {"kind": "split", "id": f"split{run['id']}_{i}", "speaker": f"src{source}-voice{i + 1}",
         "speaker_name": settings["names"][i], "transcript": "हाँ ठीक है", "source_start": a,
         "source_end": a + 2.0, "words": [], "laughs": [], "smiles": []}
        for i, a in enumerate((0.5, 3.2))
    ]  # fmt: skip
    spec = JobSpec.model_validate(job.spec)
    croot = jobs.stage_root(spec, "cpu", job.state["cpu"])
    listed = store.put_text(croot + "/metadata.jsonl", "".join(json.dumps(r) + "\n" for r in rows))
    info = store.put_json(
        croot + "/split.json",
        {"job_id": job.id, "turns": [], "stats": {"clips": 2}, "voices": [r["speaker"] for r in rows]},
    )
    store.put_json(
        croot + "/done.json",
        {"schema_version": 1, "job_id": job.id, "stage": "cpu",
         "artifacts": [listed.model_dump(), info.model_dump()], "elapsed_seconds": 5},
    )  # fmt: skip
    for _ in range(3):
        job = tick(url, job.id, store, pods)
    assert job.status == "completed"
    _sync(url, run["id"], store)
    done = api.get("/api/v1/runs", params={"source": source}).json()[0]["runs"][0]
    assert done["status"] == "done", done["error"]
    assert done["log"][-1]["text"] == "Done: 2 clips from 2 voices (2 new)"
    with session_scope(url) as s:
        clips = list(s.scalars(select(Clip).where(Clip.source_id == source).order_by(Clip.start_s)))
        split_clips = [c for c in clips if str((c.metrics or {}).get("build_id", "")).startswith("split")]
        assert len(split_clips) == 2 and {c.review_status for c in split_clips} == {"draft"}
        turns = analysis.saved_turns(s.get_one(Source, source))
    assert turns and len(turns) == 2  # who speaks when is saved too, for later jobs


def test_find_laughs_runs_here_and_rented_machines_cost_money(api, url, source, remote):  # noqa: F811
    r = api.post(
        "/api/v1/sources/process", json={"source_ids": [source], "job": "find", "where": "gpu"}, headers=MK
    )
    assert r.status_code == 422 and "runs on this Mac" in r.text
    r = api.post(
        "/api/v1/sources/process",
        json={"source_ids": [source], "job": "analyse", "where": "gpu"},
        headers=A1,
    )
    assert "only an owner or admin" in r.json()[0]["error"]


def test_try_again_after_the_cpu_machine_failed_keeps_the_gpu_result(api, url, source, remote):  # noqa: F811
    store, pods = remote, Pods()
    (item,) = api.post(
        "/api/v1/sources/process", json={"source_ids": [source], "job": "split", "where": "gpu"}, headers=MK
    ).json()
    first = item["run"]["id"]
    job = tick(url, _job(url, first).id, store, pods)
    root = _steps(store, job, ["Installing system dependencies"])
    _gpu_done(store, job, root)
    for _ in range(4):
        job = tick(url, job.id, store, pods)
    assert job.state["stage"] == "cpu" and len(pods.created) == 2  # a GPU machine, then a CPU one
    spec = JobSpec.model_validate(job.spec)
    store.put_json(
        jobs.stage_root(spec, "cpu", job.state["cpu"]) + "/error.json", {"error_type": "MemoryError"}
    )
    for _ in range(3):
        job = tick(url, job.id, store, pods)
    assert job.status == "failed"
    _sync(url, first, store)
    assert api.get("/api/v1/runs", params={"source": source}).json()[0]["runs"][0]["status"] == "failed"

    r = api.post(f"/api/v1/runs/{first}/retry", headers=MK)
    assert r.status_code == 202, r.text
    again = r.json()
    assert again["id"] != first and again["kind"] == "split" and again["where"] == "gpu"
    resumed = _job(url, again["id"])
    assert resumed.id == job.id  # the same remote job: its GPU result is kept
    assert resumed.state["stage"] == "cpu" and resumed.state["cpu"]["attempt"] == 2
    assert resumed.state["run_id"] == again["id"]
    assert store.read_json(f"{job.spec['output_uri']}/library-split.json")["run_id"] == again["id"]
    tick(url, job.id, store, pods)
    assert len(pods.created) == 3 and "--split" in pods.created[-1]["entrypoint"]  # only a CPU machine
    assert "cpu" in pods.created[-1] and "gpu" not in pods.created[-1]
    _sync(url, again["id"], store)
    page = api.get("/api/v1/runs", params={"source": source}).json()[0]["runs"][0]
    assert page["log"][0]["text"] == f"Using the GPU's results from run {first}"
    started = {s["key"] for s in page["stages"] if s["started_at"]}
    assert "cpu_start" in started and not started & {"wait", "start", "speakers", "sounds"}
