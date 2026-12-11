"""No paid compute: exercise lifecycle transitions against deterministic provider/storage doubles."""

import copy
import hashlib
import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from emotion_clips.core.errors import UserError
from emotion_clips.core.remote_contract import Artifact, JobSpec, ObjectRef, canonical_gcs_uri
from emotion_clips.core.runpod import RunPodError
from emotion_clips.core.settings import get_settings
from emotion_clips.db import session_scope
from emotion_clips.db.models import Project, RemoteMediaJob, Tenant
from emotion_clips.db.repo import get_tenant
from emotion_clips.services import remote_jobs as jobs
from emotion_clips.services.remote_stages import validate_result


class MemoryStore:
    def __init__(self):
        self.values = {}
        self.files = {}
        self.checked = []

    def pin(self, uri):
        return ObjectRef(uri=uri, generation=99, size_bytes=42)

    def put_json(self, uri, value, **kwargs):
        self.values[uri] = copy.deepcopy(value)
        data = json.dumps(value).encode()
        artifact = Artifact(
            uri=uri, generation=1, size_bytes=len(data), sha256=hashlib.sha256(data).hexdigest()
        )
        self.files[uri] = artifact
        return artifact

    def read_json(self, uri):
        return copy.deepcopy(self.values.get(uri))

    def download(self, artifact, path):
        path.write_text(json.dumps(self.values[artifact.uri]))

    def verify(self, artifact):
        self.checked.append(artifact.uri)
        if self.files.get(artifact.uri) != artifact:
            raise ValueError("corrupt artifact")


class Pods:
    def __init__(self):
        self.pods = {}
        self.created = []
        self.deleted = []
        self.ambiguous = False
        self.delay_delete = False

    def find(self, name):
        return next((p for p in self.pods.values() if p["name"] == name), None)

    def request(self, method, path):
        """RunPod's price list: the configured GPU and CPU, within the default limits."""
        s = get_settings()
        if path.startswith("/catalog/gpus"):
            return {
                "gpus": [
                    {
                        "id": s.runpod_gpu_type,
                        "secure": True,
                        "availability": "HIGH",
                        "price": {"secure": 0.5},
                    }
                ]
            }
        return {"cpus": [{"id": s.runpod_cpu_type, "price": {"securePerVcpu": 0.03}}]}

    def get(self, identity):
        return self.pods.get(identity)

    def create(self, payload):
        self.created.append(payload)
        pod = {"id": str(len(self.created)), "name": payload["name"], "status": "RUNNING"}
        self.pods[pod["id"]] = pod
        if self.ambiguous:
            raise RunPodError("response lost")
        return pod

    def terminate(self, identity, expected_name):
        assert self.pods[identity]["name"] == expected_name
        self.deleted.append(identity)
        if not self.delay_delete:
            self.pods.pop(identity)


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setenv("EMOTION_CLIPS_RUNPOD_BOOTSTRAP", "false")
    for key, value in {
        "RUNPOD_API_KEY": "test-key",
        "RUNPOD_GPU_TEMPLATE": "gpu-test",
        "RUNPOD_CPU_TEMPLATE": "cpu-test",
    }.items():
        monkeypatch.setenv("EMOTION_CLIPS_" + key, value)
    get_settings.cache_clear()


def prepare(url, store):
    with session_scope(url) as s:
        tenant = get_tenant(s)
        project = s.scalar(select(Project).where(Project.tenant_id == tenant.id))
        job = jobs.create_job(s, tenant, "gs://voice-emotion/audio/a #1.mp3", project.id, True, store)
        return job.id


def tick(url, identity, store, pods):
    with session_scope(url) as s:
        return jobs.reconcile(s, get_tenant(s), identity, store, pods)


def start(url, identity):
    with session_scope(url) as s:
        jobs.start_job(jobs.get_job(s, get_tenant(s), identity, lock=True))


def complete(store, job, stage):
    spec = JobSpec.model_validate(job.spec)
    root = jobs.stage_root(spec, stage, job.state[stage])
    artifact = store.put_json(root + "/data.json", {"data": "persisted"})
    store.put_json(
        root + "/done.json",
        {
            "schema_version": 1,
            "job_id": job.id,
            "stage": stage,
            "artifacts": [artifact.model_dump()],
            "elapsed_seconds": 3,
        },
    )


def test_draft_deduplicates_and_scopes_output(url):
    store = MemoryStore()
    identity = prepare(url, store)
    assert prepare(url, store) == identity
    with session_scope(url) as s:
        job = s.get(RemoteMediaJob, identity)
        assert job.status == "draft"
        assert job.spec["output_uri"].startswith("gs://voice-emotion/GPU_POC/")
        assert job.spec["source"]["uri"].endswith("a #1.mp3")
        tenant = Tenant(slug="outsider", name="Other")
        s.add(tenant)
        s.flush()
        with pytest.raises(UserError):
            jobs.get_job(s, tenant, identity)


def test_gpu_verified_and_terminated_before_cpu(url, configured):
    store, pods = MemoryStore(), Pods()
    identity = prepare(url, store)
    start(url, identity)
    gpu = tick(url, identity, store, pods)
    assert len(pods.created) == 1
    assert "gpu" in pods.created[0] and "cpu" not in pods.created[0]
    assert "stopAt" in pods.created[0]
    assert pods.created[0]["restarts"]["policy"] == "NEVER"
    assert "test-key" not in json.dumps(pods.created)
    complete(store, gpu, "gpu")
    pods.delay_delete = True
    assert tick(url, identity, store, pods).status == "cleaning_up"
    tick(url, identity, store, pods)
    assert len(pods.created) == 1
    pods.pods.clear()
    cpu_queued = tick(url, identity, store, pods)
    assert cpu_queued.state["stage"] == "cpu"
    assert cpu_queued.state["gpu"]["ended_at"]
    cpu = tick(url, identity, store, pods)
    assert "cpu" in pods.created[1] and "gpu" not in pods.created[1]
    complete(store, cpu, "cpu")
    pods.delay_delete = False
    tick(url, identity, store, pods)
    assert tick(url, identity, store, pods).status == "completed"
    assert not pods.pods
    assert store.checked


def test_lost_create_response_is_adopted_without_duplicate(url, configured):
    store, pods = MemoryStore(), Pods()
    identity = prepare(url, store)
    start(url, identity)
    pods.ambiguous = True
    tick(url, identity, store, pods)
    job = tick(url, identity, store, pods)
    assert job.state["gpu"]["pod_id"] == "1"
    assert len(pods.created) == 1


def test_unknown_creation_never_blindly_retries(url, configured):
    store, pods = MemoryStore(), Pods()
    identity = prepare(url, store)
    start(url, identity)
    pods.ambiguous = True
    tick(url, identity, store, pods)
    pods.pods.clear()
    for _ in range(3):
        tick(url, identity, store, pods)
    assert len(pods.created) == 1


def test_timeout_cleanup_then_retry(url, configured):
    store, pods = MemoryStore(), Pods()
    identity = prepare(url, store)
    start(url, identity)
    tick(url, identity, store, pods)
    with session_scope(url) as s:
        job = s.get(RemoteMediaJob, identity)
        state = copy.deepcopy(job.state)
        state["gpu"]["attempted_at"] = (datetime.now(UTC) - timedelta(days=2)).isoformat()
        job.state = state
    tick(url, identity, store, pods)
    failed = tick(url, identity, store, pods)
    assert failed.status == "failed" and not pods.pods
    start(url, identity)
    retry = tick(url, identity, store, pods)
    assert retry.state["gpu"]["attempt"] == 2
    assert pods.created[0]["name"] != pods.created[1]["name"]


def test_cancel_releases_compute_and_does_not_start_cpu(url, configured):
    store, pods = MemoryStore(), Pods()
    identity = prepare(url, store)
    start(url, identity)
    tick(url, identity, store, pods)
    with session_scope(url) as s:
        jobs.cancel_job(jobs.get_job(s, get_tenant(s), identity, lock=True))
    tick(url, identity, store, pods)
    from emotion_clips.api.remote import job_out

    cancelled = tick(url, identity, store, pods)
    assert cancelled.status == "cancelled"
    assert job_out(cancelled).provider_status == "TERMINATED"
    assert len(pods.created) == 1 and not pods.pods


def test_result_rejects_wrong_job_and_missing_artifacts(url):
    store = MemoryStore()
    identity = prepare(url, store)
    with session_scope(url) as s:
        spec = JobSpec.model_validate(s.get(RemoteMediaJob, identity).spec)
    with pytest.raises(ValueError):
        validate_result(
            store, {"job_id": "wrong", "stage": "gpu", "artifacts": [], "elapsed_seconds": 0}, spec, "gpu"
        )


@pytest.mark.parametrize(
    "value",
    [
        "gs://other/file.mp3",
        "https://example.org/file.mp3",
        "https://storage.googleapis.com/voice-emotion/a#b.mp3",
    ],
)
def test_gcs_rejects_other_hosts_and_unencoded_http_fragments(value):
    with pytest.raises(ValueError):
        canonical_gcs_uri(value, "voice-emotion")


def test_gcs_preserves_spaces_and_hash():
    assert (
        canonical_gcs_uri("'gs://voice-emotion/audio/a #1.mp3'", "voice-emotion")
        == "gs://voice-emotion/audio/a #1.mp3"
    )
    assert (
        canonical_gcs_uri("https://storage.googleapis.com/voice-emotion/audio/a%20%231.mp3", "voice-emotion")
        == "gs://voice-emotion/audio/a #1.mp3"
    )


def test_missing_config_blocks_paid_start(url):
    store = MemoryStore()
    identity = prepare(url, store)
    with pytest.raises(UserError, match="Configure"):
        start(url, identity)


def test_dashboard_api_draft_start_cancel_and_tenant_scope(client, configured, monkeypatch):
    store = MemoryStore()
    monkeypatch.setattr(jobs, "RemoteStorage", lambda: store)
    created = client.post(
        "/api/v1/remote-jobs", json={"source_uri": "gs://voice-emotion/audio/test.wav", "project_id": 1}
    )
    assert created.status_code == 201
    value = created.json()
    assert value["status"] == "draft" and value["gpu_seconds"] == 0
    identity = value["id"]
    assert client.get("/api/v1/remote-jobs").json()[0]["id"] == identity
    assert client.get("/api/v1/remote-jobs/configuration").json()["blockers"] == []
    assert client.post(f"/api/v1/remote-jobs/{identity}/start").json()["status"] == "queued"
    assert client.post(f"/api/v1/remote-jobs/{identity}/start").status_code == 422
    assert client.post(f"/api/v1/remote-jobs/{identity}/cancel").json()["status"] == "cancelling"
    assert (
        client.post(
            "/api/v1/remote-jobs", json={"source_uri": "gs://other/test.wav", "project_id": 1}
        ).status_code
        == 422
    )


def test_invalid_completion_cleans_up_without_cpu(url, configured):
    store, pods = MemoryStore(), Pods()
    identity = prepare(url, store)
    start(url, identity)
    gpu = tick(url, identity, store, pods)
    complete(store, gpu, "gpu")
    store.files.clear()
    tick(url, identity, store, pods)
    assert tick(url, identity, store, pods).status == "failed"
    assert len(pods.created) == 1 and not pods.pods


def test_capacity_falls_back_only_to_approved_gpu(url, configured, monkeypatch):
    monkeypatch.setenv("EMOTION_CLIPS_RUNPOD_GPU_CANDIDATES", '["first", "second"]')
    get_settings.cache_clear()
    store, pods = MemoryStore(), Pods()
    identity = prepare(url, store)
    start(url, identity)
    pods.request = lambda *args: {
        "gpus": [
            {"id": name, "secure": True, "availability": "LOW", "price": {"secure": price}}
            for name, price in [("unapproved", 0.1), ("first", 0.57), ("second", 0.59)]
        ]
    }
    original = pods.create

    def capacity(payload):
        if payload["gpu"]["id"] == "first":
            raise RunPodError("capacity", 400, capacity=True)
        return original(payload)

    pods.create = capacity
    first = tick(url, identity, store, pods)
    assert first.status == "queued"
    assert first.state["rejected_gpu_types"] == ["first"]
    second = tick(url, identity, store, pods)
    assert second.status == "running"
    assert len(pods.created) == 1
    assert pods.created[0]["gpu"]["id"] == "second"
    assert pods.created[0]["gpu"]["minRamPerGpu"] == 31


def test_capacity_exhaustion_stops_without_other_gpu(url, configured, monkeypatch):
    monkeypatch.setenv("EMOTION_CLIPS_RUNPOD_GPU_CANDIDATES", '["only"]')
    get_settings.cache_clear()
    store, pods = MemoryStore(), Pods()
    identity = prepare(url, store)
    start(url, identity)
    pods.request = lambda *args: {
        "gpus": [{"id": "only", "secure": True, "availability": "LOW", "price": {"secure": 0.57}}]
    }

    def capacity(payload):
        raise RunPodError("capacity", 400, capacity=True)

    pods.create = capacity
    assert tick(url, identity, store, pods).status == "queued"
    final = tick(url, identity, store, pods)
    assert final.status == "failed"
    assert final.error == "No approved GPU is currently available within the price limit"
    assert pods.created == []


def test_dashboard_retains_bootstrap_and_worker_timings(url, configured):
    from emotion_clips.api.remote import job_out

    store, pods = MemoryStore(), Pods()
    identity = prepare(url, store)
    start(url, identity)
    job = tick(url, identity, store, pods)
    spec = JobSpec.model_validate(job.spec)
    root = jobs.stage_root(spec, "gpu", job.state["gpu"])
    installed = {
        "name": "Installing Python dependencies",
        "status": "completed",
        "started_at": jobs.now_iso(),
        "ended_at": jobs.now_iso(),
        "elapsed_seconds": 12,
    }
    analyzing = {
        "name": "Speaker analysis: segmentation",
        "status": "running",
        "started_at": jobs.now_iso(),
        "elapsed_seconds": 6,
    }
    store.put_json(root + "/bootstrap.json", {"step": installed["name"], "steps": [installed]})
    store.put_json(
        root + "/progress.json",
        {"step": analyzing["name"], "steps": [analyzing], "completed": 12, "total": 100},
    )
    job = tick(url, identity, store, pods)
    out = job_out(job)
    assert [step.name for step in out.timeline][-2:] == [installed["name"], analyzing["name"]]
    assert out.gpu_status == "allocated"
    assert out.progress.completed == 12
    assert out.allocated_cpu_cores == 0
    # A mutable GCS generation can disappear between metadata and download during a heartbeat.
    # An unavailable worker snapshot must not regress the UI to old installation progress.
    store.values.pop(root + "/progress.json")
    again = job_out(tick(url, identity, store, pods))
    assert again.progress.step == analyzing["name"]
    assert again.timeline[-1].name == analyzing["name"]


def test_batch_preparation_is_free_idempotent_and_blocks_member_launch(url, configured):
    store = MemoryStore()
    first = prepare(url, store)
    with session_scope(url) as s:
        tenant = get_tenant(s)
        second = jobs.create_job(s, tenant, "gs://voice-emotion/audio/second.mp3", 1, True, store)
        batch = jobs.create_batch(s, tenant, [first, second.id], store)
        assert batch.status == "draft"
        assert len(batch.spec["recordings"]) == 2
        assert jobs.create_batch(s, tenant, [first, second.id], store).id == batch.id
        assert s.get(RemoteMediaJob, first).status == "batched"
        with pytest.raises(UserError, match="shared batch"):
            jobs.start_job(s.get(RemoteMediaJob, first))
        with pytest.raises(UserError, match="shared batch"):
            jobs.cancel_job(s.get(RemoteMediaJob, first))
        jobs.start_job(batch)
        assert batch.status == "queued"


def test_batch_rejects_completed_duplicates_and_cross_tenant(url, configured):
    store = MemoryStore()
    identity = prepare(url, store)
    with session_scope(url) as s:
        tenant = get_tenant(s)
        with pytest.raises(UserError, match="distinct"):
            jobs.create_batch(s, tenant, [identity, identity], store)
        s.get(RemoteMediaJob, identity).status = "completed"
        with pytest.raises(UserError, match="unprocessed"):
            jobs.create_batch(s, tenant, [identity], store)
        outsider = Tenant(slug="batch-outsider", name="Other")
        s.add(outsider)
        s.flush()
        with pytest.raises(UserError, match="tenant"):
            jobs.create_batch(s, outsider, [identity], store)


def test_reprocessing_preserves_original_results_and_catalog_prefers_new_draft(url, monkeypatch):
    store = MemoryStore()
    identity = prepare(url, store)
    store.recordings = lambda: [
        {
            "uri": "gs://voice-emotion/audio/a #1.mp3",
            "generation": 99,
            "size_bytes": 42,
            "file_name": "a #1.mp3",
        }
    ]
    monkeypatch.setattr(jobs, "RemoteStorage", lambda: store)
    with session_scope(url) as s:
        tenant = get_tenant(s)
        original = s.get(RemoteMediaJob, identity)
        original.status = "completed"
        again = jobs.reprocess_job(s, tenant, identity)
        assert original.status == "completed" and again.status == "draft"
        assert original.spec["output_uri"] != again.spec["output_uri"]
        assert jobs.recording_catalog(s, tenant, 1)[0]["job_id"] == again.id


def test_only_one_paid_parent_can_allocate(url, configured):
    store, pods = MemoryStore(), Pods()
    first = prepare(url, store)
    with session_scope(url) as s:
        other = jobs.create_job(s, get_tenant(s), "gs://voice-emotion/audio/other.mp3", 1, True, store)
        other_id = other.id
    start(url, first)
    start(url, other_id)
    tick(url, first, store, pods)
    queued = tick(url, other_id, store, pods)
    assert queued.status == "queued"
    assert len(pods.created) == 1


def test_batch_uses_two_pods_and_updates_every_recording(url, configured):
    store, pods = MemoryStore(), Pods()
    first = prepare(url, store)
    with session_scope(url) as s:
        tenant = get_tenant(s)
        second = jobs.create_job(s, tenant, "gs://voice-emotion/audio/second.mp3", 1, True, store)
        batch = jobs.create_batch(s, tenant, [first, second.id], store)
        identity, members = batch.id, [first, second.id]
    start(url, identity)
    for stage in ["gpu", "cpu"]:
        batch = tick(url, identity, store, pods)
        assert batch.status == "running"
        entries = []
        for child in batch.spec["recordings"]:
            root = f"{child['output_uri']}/{stage}/batch-{identity}-1"
            artifact = store.put_json(root + "/data.json", {"persisted": True})
            store.put_json(
                root + "/done.json",
                {
                    "job_id": child["job_id"],
                    "stage": stage,
                    "artifacts": [artifact.model_dump()],
                    "elapsed_seconds": 1,
                },
            )
            entries.append({"job_id": child["job_id"], "result_uri": root + "/done.json"})
        root = jobs.stage_root(JobSpec.model_validate(batch.spec), stage, batch.state[stage])
        artifact = store.put_json(root + "/batch-index.json", {"recordings": entries})
        store.put_json(
            root + "/done.json",
            {"job_id": identity, "stage": stage, "artifacts": [artifact.model_dump()], "elapsed_seconds": 3},
        )
        assert tick(url, identity, store, pods).status == "cleaning_up"
        finished = tick(url, identity, store, pods)
        assert finished.status == ("queued" if stage == "gpu" else "completed")
    assert len(pods.created) == 2 and not pods.pods
    with session_scope(url) as s:
        for member in members:
            child = s.get(RemoteMediaJob, member)
            assert child.status == "completed"
            assert child.state["gpu"]["verified"] and child.state["cpu"]["verified"]


def test_batch_with_saved_gpu_results_starts_on_cpu_without_gpu_charge(url, configured):
    store = MemoryStore()
    identity = prepare(url, store)
    with session_scope(url) as s:
        child = s.get(RemoteMediaJob, identity)
        child.state = {
            "stage": "cpu",
            "gpu": {
                "attempt": 1,
                "verified": True,
                "result_uri": child.spec["output_uri"] + "/gpu/attempt-1/done.json",
            },
        }
        complete(store, child, "gpu")
        child.status = "failed"
        batch = jobs.create_batch(s, get_tenant(s), [identity], store)
        assert batch.state["stage"] == "cpu"
        assert batch.state["gpu"]["verified"]
        assert jobs.elapsed_seconds(batch.state["gpu"]) == 0


def test_batch_cancel_propagates_to_members(url, configured):
    store, pods = MemoryStore(), Pods()
    identity = prepare(url, store)
    with session_scope(url) as s:
        batch = jobs.create_batch(s, get_tenant(s), [identity], store)
        parent_id = batch.id
    start(url, parent_id)
    tick(url, parent_id, store, pods)
    with session_scope(url) as s:
        jobs.cancel_job(jobs.get_job(s, get_tenant(s), parent_id, lock=True))
    tick(url, parent_id, store, pods)
    assert tick(url, parent_id, store, pods).status == "cancelled"
    with session_scope(url) as s:
        assert s.get(RemoteMediaJob, identity).status == "cancelled"
    assert not pods.pods and len(pods.created) == 1


def test_batch_api_only_prepares_until_explicit_start(client, configured, monkeypatch):
    store = MemoryStore()
    monkeypatch.setattr(jobs, "RemoteStorage", lambda: store)
    ids = []
    for name in ["first", "second"]:
        response = client.post(
            "/api/v1/remote-jobs",
            json={"source_uri": f"gs://voice-emotion/audio/{name}.wav", "project_id": 1},
        )
        ids.append(response.json()["id"])
    created = client.post("/api/v1/remote-jobs/batches", json={"job_ids": ids})
    assert created.status_code == 201
    parent = created.json()
    assert parent["status"] == "draft" and parent["recording_count"] == 2
    assert parent["gpu_seconds"] == 0 and parent["cpu_seconds"] == 0
    assert client.post(f"/api/v1/remote-jobs/{ids[0]}/start").status_code == 422
    assert client.post(f"/api/v1/remote-jobs/{parent['id']}/start").json()["status"] == "queued"


def test_rejected_batch_placement_marks_members_failed(url, configured):
    store, pods = MemoryStore(), Pods()
    identity = prepare(url, store)
    with session_scope(url) as s:
        batch = jobs.create_batch(s, get_tenant(s), [identity], store)
        parent_id = batch.id

    def rejected(payload):
        raise RunPodError("rejected", 400)

    pods.create = rejected
    start(url, parent_id)
    assert tick(url, parent_id, store, pods).status == "failed"
    with session_scope(url) as s:
        assert s.get(RemoteMediaJob, identity).status == "failed"


def test_cancelling_draft_batch_updates_members_without_compute(client, configured, monkeypatch):
    store = MemoryStore()
    monkeypatch.setattr(jobs, "RemoteStorage", lambda: store)
    child = client.post(
        "/api/v1/remote-jobs", json={"source_uri": "gs://voice-emotion/audio/draft.wav", "project_id": 1}
    ).json()
    parent = client.post("/api/v1/remote-jobs/batches", json={"job_ids": [child["id"]]}).json()
    assert client.post(f"/api/v1/remote-jobs/{parent['id']}/cancel").json()["status"] == "cancelled"
    rows = client.get("/api/v1/remote-jobs").json()
    assert all(row["status"] == "cancelled" for row in rows)
