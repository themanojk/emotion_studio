"""Library jobs on the shared machines: one GPU machine and one CPU machine work through several
recordings in turn (a pipeline: the GPU on recording 2 while the CPU does recording 1), instead of
a machine set up and removed per recording. No paid compute: the provider, the bucket, the
machine's processes and its clock are stand-ins."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from emotion_clips.core.media import local_media
from emotion_clips.core.remote_contract import JobSpec
from emotion_clips.core.settings import get_settings
from emotion_clips.db import Source, session_scope
from emotion_clips.db.models import Clip, RemoteMediaJob, Tenant
from emotion_clips.services import remote_jobs as jobs
from emotion_clips.services import remote_lanes as lanes
from emotion_clips.services import remote_library as lib
from emotion_clips.services import split as split_service
from test_api_review import MK
from test_jobs import source  # noqa: F401  (fixture)
from test_moments import api  # noqa: F401  (fixture)
from test_remote_jobs import MemoryStore, Pods, configured, tick  # noqa: F401  (fixture)
from test_remote_library import GS, Store, _gpu_done, _job, _steps, _sync

GS2 = "gs://voice-emotion/system_upload/tenants/1/projects/1/raw/second.wav"


@pytest.fixture
def shared(api, url, source, configured, monkeypatch, tmp_path):  # noqa: F811
    """Two recordings in the bucket, and the shared machines on (the default)."""
    monkeypatch.setenv("EMOTION_CLIPS_DATA", str(tmp_path / "data"))
    from emotion_clips.core.settings import get_settings

    get_settings.cache_clear()
    with session_scope(url) as s:
        first = s.get_one(Source, source)
        here = local_media(str(first.path))
        first.path = GS
        copy = Source(
            **{
                c.name: getattr(first, c.name)
                for c in Source.__table__.columns
                if c.name not in ("id", "sha256", "normalized_sha256", "youtube_video_id", "seq")
            }
        )
        copy.sha256, copy.seq, copy.file_name, copy.path = "1" * 64, 999, "second.wav", GS2
        s.add(copy)
        s.flush()
        second = copy.id
    store = Store()
    store.second = second
    monkeypatch.setattr(jobs, "RemoteStorage", lambda: store)
    monkeypatch.setattr(lib, "RemoteStorage", lambda: store)
    monkeypatch.setattr(
        split_service, "local_media", lambda value: here if value in (GS, GS2) else local_media(value)
    )
    return store


def _lane(url, identity):
    with session_scope(url) as s:
        lane = s.get_one(RemoteMediaJob, identity)
        s.expunge_all()
        return lane


def _machine(store, lane, running=(), finished=(), stopped=False):
    """The shared machine's own report: what it works on, what it finished, a fresh check-in."""
    now = datetime.now(UTC).isoformat()
    status = {
        "running": {str(n): now for n in running},
        "finished": {str(n): {"ended_at": now, "exit_code": 0} for n in finished},
        "heartbeat_at": now,
        "idle_since": None,
    }
    if stopped:
        status["stopped_at"] = now
    store.put_json(f"{lane.spec['output_uri']}/lane.json", status)


def _page(api, source):  # noqa: F811
    return api.get("/api/v1/runs", params={"source": source}).json()[0]["runs"][0]


def _clip_list(store, job, run_id, source):  # noqa: F811
    """The CPU machine's clip list for one recording."""
    rows = [
        {"kind": "split", "id": f"split{run_id}_{i}", "speaker": f"src{source}-voice{i + 1}",
         "speaker_name": f"Voice {i + 1}", "transcript": "हाँ ठीक है", "source_start": a,
         "source_end": a + 2.0, "words": [], "laughs": [], "smiles": []}
        for i, a in enumerate((0.5, 3.2))
    ]  # fmt: skip
    root = jobs.stage_root(JobSpec.model_validate(job.spec), "cpu", job.state["cpu"])
    listed = store.put_text(root + "/metadata.jsonl", "".join(json.dumps(r) + "\n" for r in rows))
    info = store.put_json(
        root + "/split.json",
        {"job_id": job.id, "turns": [], "stats": {"clips": 2}, "voices": [r["speaker"] for r in rows]},
    )
    store.put_json(
        root + "/done.json",
        {"schema_version": 1, "job_id": job.id, "stage": "cpu",
         "artifacts": [listed.model_dump(), info.model_dump()], "elapsed_seconds": 5},
    )  # fmt: skip


def test_two_splits_share_one_gpu_machine_and_one_cpu_machine(api, url, source, shared):  # noqa: F811
    store, pods, second = shared, Pods(), shared.second
    made = api.post(
        "/api/v1/sources/process",
        json={"source_ids": [source, second], "job": "split", "where": "gpu"},
        headers=MK,
    ).json()
    assert [m["error"] for m in made] == [None, None], made
    r1, r2 = (m["run"]["id"] for m in made)
    j1, j2 = _job(url, r1), _job(url, r2)
    assert j1.state["lanes"] and j2.state["lanes"]

    # both join one queue for the GPU machine; the first is next, the second waits behind it
    j1, j2 = tick(url, j1.id, store, pods), tick(url, j2.id, store, pods)
    gpu = j1.state["gpu"]["lane"]
    assert j2.state["gpu"]["lane"] == gpu and not pods.created
    assert (j1.state["gpu"]["ahead"], j2.state["gpu"]["ahead"]) == (0, 1)
    _sync(url, r1, store)
    _sync(url, r2, store)
    assert _page(api, source)["status"] == "running"
    waiting = _page(api, second)
    assert (
        waiting["status"] == "queued" and waiting["step"] == "Waiting for the GPU machine: 1 recording ahead"
    )

    lane = tick(url, gpu, store, pods)  # the lane's own pass starts the one GPU machine
    assert len(pods.created) == 1 and lane.status == "running"
    command = pods.created[0]["entrypoint"]
    assert command[3] == "lane" and command[command.index("--jobs") + 1] == "1"
    queue = store.read_json(f"{lane.spec['output_uri']}/queue.json")
    assert [i["job"] for i in queue["items"]] == [j1.id, j2.id]
    assert queue["items"][0]["args"][:3] == ["stage", "--spec", f"{j1.spec['output_uri']}/spec.json"]
    assert not [j for j in api.get("/api/v1/remote-jobs").json() if j["id"] == gpu]  # not a recording

    # the machine analyses recording 1 ...
    _machine(store, lane, running=[1])
    tick(url, gpu, store, pods)
    root = _steps(store, j1, ["Downloading source", "Speaker analysis: embeddings"])
    _gpu_done(store, j1, root)
    j1 = tick(url, j1.id, store, pods)
    assert j1.state["stage"] == "cpu" and j1.status == "queued"
    j1 = tick(url, j1.id, store, pods)  # ... which joins the CPU machine's queue
    cpu = j1.state["cpu"]["lane"]
    assert cpu != gpu
    tick(url, cpu, store, pods)
    assert len(pods.created) == 2 and "cpu" in pods.created[1]
    command = pods.created[1]["entrypoint"]
    assert command[command.index("--stage") + 1] == "cpu" and command[command.index("--jobs") + 1] == "2"
    cpu_queue = store.read_json(f"{_lane(url, cpu).spec['output_uri']}/queue.json")
    assert "--split" in cpu_queue["items"][0]["args"]

    # ... and goes on to recording 2 while the CPU machine makes recording 1's clip list
    _machine(store, lane, running=[2], finished=[1])
    tick(url, gpu, store, pods)
    j2 = tick(url, j2.id, store, pods)
    assert j2.status == "running" and len(pods.pods) == 2  # both machines at work at once
    shown = {m["stage"]: m for m in api.get("/api/v1/remote-jobs/machines").json()}
    assert shown["gpu"]["phase"] == "working" and shown["gpu"]["machine"]
    assert [(i["seq"], i["state"]) for i in shown["gpu"]["items"]] == [(1, "done"), (2, "working")]
    assert shown["gpu"]["items"][1]["step"] == "Starting" and shown["gpu"]["items"][1]["run_id"] == r2
    assert shown["cpu"]["jobs_at_once"] == 2 and shown["cpu"]["items"][0]["state"] == "waiting"
    _sync(url, r2, store)
    assert _page(api, second)["status"] == "running"
    root2 = _steps(store, j2, ["Downloading source", "Speaker analysis: embeddings"])
    _gpu_done(store, j2, root2)
    j2 = tick(url, j2.id, store, pods)
    j2 = tick(url, j2.id, store, pods)
    assert j2.state["cpu"]["lane"] == cpu and j2.state["cpu"]["seq"] == 2
    assert len(pods.created) == 2  # no machine of its own: the CPU machine takes it too

    for job, run_id, src in ((j1, r1, source), (j2, r2, second)):
        _clip_list(store, job, run_id, src)
        assert tick(url, job.id, store, pods).status == "completed"
        _sync(url, run_id, store)
        page = _page(api, src)
        assert page["status"] == "done", page["error"]
        assert page["log"][-1]["text"] == "Done: 2 clips from 2 voices (2 new)"
        texts = [line["text"] for line in page["log"]]
        assert "Waiting for the CPU machine" in texts
    started = {s["key"] for s in _page(api, second)["stages"] if s["started_at"]}
    assert {"wait", "start", "speakers", "cpu_wait", "import"} <= started
    with session_scope(url) as s:
        for src in (source, second):
            got = [c for c in s.scalars(select(Clip).where(Clip.source_id == src))]
            assert (
                len([c for c in got if str((c.metrics or {}).get("build_id", "")).startswith("split")]) == 2
            )

    # with nothing more to do each machine stops, and the coordinator removes it
    with session_scope(url) as s:  # opened hours ago: shown for half an hour after it stops
        for lane in s.scalars(select(RemoteMediaJob).where(RemoteMediaJob.id.in_([gpu, cpu]))):
            lane.created_at = lane.updated_at = lane.created_at - timedelta(hours=2)
    for identity in (gpu, cpu):
        _machine(store, _lane(url, identity), stopped=True)
        assert tick(url, identity, store, pods).status == "cleaning_up"
        assert tick(url, identity, store, pods).status == "completed"
    assert len(pods.deleted) == 2 and not pods.pods and len(pods.created) == 2
    shown = api.get("/api/v1/remote-jobs/machines").json()
    assert sorted(m["phase"] for m in shown) == ["stopped", "stopped"]


def test_a_recording_waits_for_a_new_machine_or_fails_with_the_machines_reason(api, url, source, shared):  # noqa: F811
    store, pods, second = shared, Pods(), shared.second
    made = api.post(
        "/api/v1/sources/process",
        json={"source_ids": [source, second], "job": "analyse", "where": "gpu"},
        headers=MK,
    ).json()
    r1, r2 = (m["run"]["id"] for m in made)
    j1 = tick(url, _job(url, r1).id, store, pods)
    j2 = tick(url, _job(url, r2).id, store, pods)
    first = j1.state["gpu"]["lane"]
    tick(url, first, store, pods)

    # the machine stops (idle, out of time) before it reached recording 2: it joins a new one
    _machine(store, _lane(url, first), running=[1], stopped=False)
    root = _steps(store, j1, ["Downloading source"])
    _gpu_done(store, j1, root)
    assert tick(url, j1.id, store, pods).status == "completed"  # an analysis: no CPU part
    _machine(store, _lane(url, first), finished=[1], stopped=True)
    tick(url, first, store, pods)
    assert tick(url, first, store, pods).status == "completed"
    j2 = tick(url, j2.id, store, pods)
    again = j2.state["gpu"]["lane"]
    assert again != first and j2.state["gpu"]["seq"] == 1 and j2.status == "queued"

    # the new machine can't be had: the recording fails with that reason, not silently
    class NoGPU(Pods):
        def request(self, method, path):
            return {"gpus": []} if path.startswith("/catalog/gpus") else super().request(method, path)

    lane = tick(url, again, store, NoGPU())
    assert lane.status == "failed" and "No approved GPU" in lane.error
    j2 = tick(url, j2.id, store, pods)
    assert j2.status == "failed" and j2.error.startswith("The shared GPU machine failed: No approved GPU")


def test_cancel_takes_a_recording_out_of_the_queue(api, url, source, shared):  # noqa: F811
    store, pods = shared, Pods()
    (made,) = api.post(
        "/api/v1/sources/process", json={"source_ids": [source], "job": "analyse", "where": "gpu"}, headers=MK
    ).json()
    run_id = made["run"]["id"]
    job = tick(url, _job(url, run_id).id, store, pods)
    gpu = job.state["gpu"]["lane"]
    assert api.post(f"/api/v1/runs/{run_id}/cancel", headers=MK).status_code == 200
    _sync(url, run_id, store)
    assert tick(url, job.id, store, pods).status == "cancelled"
    lane = _lane(url, gpu)
    assert lane.state["items"][0]["cancelled"]
    assert store.read_json(f"{lane.spec['output_uri']}/queue.json")["items"][0]["cancelled"]
    assert tick(url, gpu, store, pods).status == "completed" and not pods.created  # never started


class Proc:
    """A recording's process on the machine."""

    def __init__(self, args):
        self.args, self.code, self.stopped = args, None, False

    def poll(self):
        return self.code

    def terminate(self):
        self.stopped, self.code = True, -15

    def kill(self):
        self.code = -9


def test_the_machine_runs_its_queue_in_turn_then_stops_when_idle(monkeypatch, tmp_path):
    from emotion_clips.core.settings import get_settings

    get_settings.cache_clear()
    store, root = MemoryStore(), "gs://voice-emotion/GPU_POC/lane-x"

    def item(n, **more):
        return {
            "seq": n,
            "job": f"j{n}",
            "args": ["stage", str(n)],
            "root": f"{root}/r{n}",
            **more,
        }

    store.put_json(f"{root}/queue.json", {"items": [item(1), item(2), item(3), item(4, cancelled=True)]})
    procs: list[Proc] = []
    now = [datetime(2026, 12, 11, 6, 0, tzinfo=UTC)]
    turns = []

    def step(_seconds):
        """One loop on the machine: what happened to the recordings meanwhile."""
        turns.append(json.loads(json.dumps(store.read_json(f"{root}/lane.json"))))
        n = len(turns)
        if n == 1:
            assert [p.args[1] for p in procs] == ["1", "2"]  # two at once, in order
            procs[0].code = 0
        elif n == 2:
            assert [p.args[1] for p in procs] == ["1", "2", "3"]  # the third as soon as one ends
            procs[1].code = -9  # killed: out of memory, with no error of its own
            queue = store.read_json(f"{root}/queue.json")
            queue["items"][2]["cancelled"] = True
            store.put_json(f"{root}/queue.json", queue)
        now[0] += timedelta(seconds=60)

    until = now[0] + timedelta(hours=4)
    lanes.run_lane(root, "cpu", 2, 180, until, store=store, start=lambda a: procs.append(Proc(a)) or procs[-1],
                   clock=lambda: now[0], sleep=step)  # fmt: skip
    assert len(procs) == 3 and procs[2].stopped  # cancelled while it ran: stopped
    error = store.read_json(f"{root}/r2/error.json")
    assert error["error_type"] == "OutOfMemory"
    assert store.read_json(f"{root}/r3/error.json") is None  # cancelled: not an error
    last = store.read_json(f"{root}/lane.json")
    assert last["stopped_at"] and set(last["finished"]) == {"1", "2", "3", "4"}
    assert "cancelled" in last["finished"]["4"] and not last["running"]
    assert turns[0]["running"].keys() == {"1", "2"} and turns[0]["idle_since"] is None
    # it stopped 3 minutes after its last recording, not before
    assert (
        datetime.fromisoformat(last["stopped_at"]) - datetime.fromisoformat(last["idle_since"])
    ).seconds >= 180

    # too little time left to finish a recording: it takes none and stops
    store2, procs2 = MemoryStore(), []
    store2.put_json(f"{root}/queue.json", {"items": [item(1)]})
    lanes.run_lane(root, "gpu", 1, 180, now[0] + timedelta(minutes=30), store=store2,
                   start=lambda a: procs2.append(a), clock=lambda: now[0], sleep=lambda _: None)  # fmt: skip
    assert not procs2 and store2.read_json(f"{root}/lane.json")["stopped_at"]


def test_another_coordinator_cannot_double_queue_or_transcribe_an_analysis(api, url, source, shared):  # noqa: F811
    """An older copy of the app on the same database: it overwrites a recording's notes (so this
    one would queue it again) and moves a finished analysis on to a CPU stage."""
    store, pods = shared, Pods()
    (made,) = api.post(
        "/api/v1/sources/process", json={"source_ids": [source], "job": "analyse", "where": "gpu"}, headers=MK
    ).json()
    run_id = made["run"]["id"]
    job = tick(url, _job(url, run_id).id, store, pods)
    gpu = job.state["gpu"]["lane"]
    with session_scope(url) as s:  # its place in the queue, forgotten
        row = s.get_one(RemoteMediaJob, job.id)
        row.state = {**row.state, "gpu": {"attempt": 1, "pod_id": "theirs"}}
    job = tick(url, job.id, store, pods)
    assert job.state["gpu"]["seq"] == 1 and len(_lane(url, gpu).state["items"]) == 1  # not queued twice

    _machine(store, _lane(url, gpu), running=[1])
    _gpu_done(store, job, _steps(store, job, ["Downloading source"]))
    assert tick(url, job.id, store, pods).status == "completed"
    with session_scope(url) as s:  # ... and moved on to a CPU stage, which this one then queued
        row = s.get_one(RemoteMediaJob, job.id)
        cpu = lanes.open_lane(s, s.get_one(Tenant, row.project_id), "cpu", row)
        seq = lanes.enqueue(store, cpu, row, ["stage"], "root")
        row.state = {**row.state, "stage": "cpu", "cpu": {"attempt": 1, "lane": cpu.id, "seq": seq}}
        row.status = "queued"
        cpu_id = cpu.id
    job = tick(url, job.id, store, pods)
    assert job.status == "completed" and job.state["stage"] == "gpu"  # an analysis: no CPU part
    assert _lane(url, cpu_id).state["items"][0]["cancelled"]


def test_remote_cpu_does_a_whole_split_on_one_cpu_machine(api, url, source, shared):  # noqa: F811
    """ "Remote CPU": no GPU at all. One shared CPU machine, with the analysis's models too, finds
    who speaks when on its cores, then makes the clip list; a split here's CPU machines aren't it."""
    store, pods = shared, Pods()
    (made,) = api.post(
        "/api/v1/sources/process", json={"source_ids": [source], "job": "split", "where": "cpu"}, headers=MK
    ).json()
    assert made["error"] is None and made["run"]["where"] == "cpu"
    run_id = made["run"]["id"]
    job = _job(url, run_id)
    assert job.spec["options"]["device"] == "cpu" and job.state["machine"] == "cpu"
    _sync(url, run_id, store)
    page = _page(api, source)
    assert page["stages"][0]["label"] == "Waiting for a CPU machine" and page["where"] == "cpu"

    job = tick(url, job.id, store, pods)
    machine = job.state["gpu"]["lane"]  # the analysis: on the CPU machine
    lane = tick(url, machine, store, pods)
    assert lane.state["stage"] == "cpu" and lane.state["analysis"]
    (created,) = pods.created
    assert "cpu" in created and "gpu" not in created
    command = created["entrypoint"]
    assert command[command.index("--stage") + 1] == "cpu" and command[command.index("--jobs") + 1] == "1"
    assert created["env"]["EMOTION_ANALYSIS_THREADS"] == str(get_settings().runpod_cpu_cores)
    queue = store.read_json(f"{lane.spec['output_uri']}/queue.json")
    first = queue["items"][0]["args"]
    assert queue["items"][0]["stage"] == "gpu" and first[first.index("--stage") + 1] == "gpu"

    _machine(store, _lane(url, machine), running=[1])
    _gpu_done(store, job, _steps(store, job, ["Downloading source", "Speaker analysis: embeddings"]))
    job = tick(url, job.id, store, pods)
    assert job.state["stage"] == "cpu" and job.status == "queued"
    # the clip list on the same machine, right after (no second machine, no handing over)
    job = tick(url, job.id, store, pods)
    assert job.state["cpu"]["lane"] == machine and job.state["cpu"]["seq"] == 2
    assert len(pods.created) == 1
    shown = api.get("/api/v1/remote-jobs/machines").json()
    assert [(m["stage"], m["analysis"], m["jobs_at_once"]) for m in shown] == [("cpu", True, 1)]

    _clip_list(store, job, run_id, source)
    assert tick(url, job.id, store, pods).status == "completed"
    _sync(url, run_id, store)
    page = _page(api, source)
    assert page["status"] == "done", page["error"]
    labels = [s["label"] for s in page["stages"] if s["started_at"]]
    assert "Waiting for a GPU" not in labels and "Starting the CPU machine" in labels

    # a split on the rented GPU meanwhile gets the usual machines, not this one
    with session_scope(url) as s:
        row = s.get_one(RemoteMediaJob, job.id)
        assert lanes.open_lane(s, s.get_one(Tenant, row.project_id), "cpu", row).id != machine


def test_a_gpu_job_spec_leaves_the_device_unsaid():
    """Workers from before Remote CPU refuse unknown fields: a GPU job's spec reads the same."""
    from emotion_clips.core.remote_contract import AnalysisOptions

    usual = AnalysisOptions(diarization_model="m", vosk_model="v", categories_sha256="x")
    assert "device" not in usual.model_dump(mode="json")
    again = AnalysisOptions.model_validate(usual.model_dump(mode="json"))
    assert again.device == "cuda"
    cpu = AnalysisOptions(diarization_model="m", vosk_model="v", categories_sha256="x", device="cpu")
    assert AnalysisOptions.model_validate(cpu.model_dump(mode="json")).device == "cpu"


def test_a_split_after_a_remote_analysis_reuses_it(api, url, source, shared):  # noqa: F811
    """Analysed on a rented machine already: the split makes only the clip list, from that
    analysis (the same remote job), with no GPU and no analysis again."""
    store, pods = shared, Pods()
    (made,) = api.post(
        "/api/v1/sources/process", json={"source_ids": [source], "job": "analyse", "where": "gpu"}, headers=MK
    ).json()
    analysed = made["run"]["id"]
    job = tick(url, _job(url, analysed).id, store, pods)
    gpu = job.state["gpu"]["lane"]
    _machine(store, _lane(url, gpu), running=[1])
    _gpu_done(store, job, _steps(store, job, ["Downloading source"]))
    assert tick(url, job.id, store, pods).status == "completed"
    _sync(url, analysed, store)
    assert _page(api, source)["status"] == "done"

    (made,) = api.post(
        "/api/v1/sources/process", json={"source_ids": [source], "job": "split", "where": "cpu"}, headers=MK
    ).json()
    assert made["error"] is None
    split = made["run"]["id"]
    again = _job(url, split)
    assert again.id == job.id and again.state["stage"] == "cpu" and again.state["cpu"]["attempt"] == 1
    assert "only" not in again.state and "machine" not in again.state  # the usual CPU machine
    again = tick(url, again.id, store, pods)
    cpu = again.state["cpu"]["lane"]
    assert cpu != gpu and not _lane(url, cpu).state.get("analysis")
    (item,) = store.read_json(f"{_lane(url, cpu).spec['output_uri']}/queue.json")["items"]
    assert item["stage"] == "cpu" and "--split" in item["args"]
    assert len(_lane(url, gpu).state["items"]) == 1  # the GPU machine got nothing new

    _clip_list(store, again, split, source)
    assert tick(url, again.id, store, pods).status == "completed"
    _sync(url, split, store)
    page = _page(api, source)
    assert page["status"] == "done", page["error"]
    assert page["log"][0]["text"] == f"Using the analysis from run {analysed}"
    assert page["log"][-1]["text"] == "Done: 2 clips from 2 voices (2 new)"
    started = {s["key"] for s in page["stages"] if s["started_at"]}
    assert not started & {"start", "speakers", "sounds"}  # nothing analysed again


def test_the_clip_list_after_an_analysis_gets_a_folder_of_its_own():
    """An analysis another coordinator once sent to a CPU machine (its files in cpu/attempt-1):
    the split's clip list is attempt 2, so those files are never taken for it."""
    job = RemoteMediaJob(
        state={"stage": "cpu", "only": "gpu", "gpu": {"verified": True}, "cpu": {"attempt": 1, "seq": 3}},
        status="completed",
    )
    lib._clip_list_next(job)
    assert job.state["stage"] == "cpu" and job.state["cpu"] == {"attempt": 2}
    assert job.state["history"][0]["seq"] == 3 and "only" not in job.state and job.status == "queued"
