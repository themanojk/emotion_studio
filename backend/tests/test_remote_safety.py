"""Remote processing never gets a team stuck, never launches above the price limits, looks after
every team, and leaves paid starts to owners and admins (the review of the RunPod merge)."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from emotion_clips.core.errors import UserError
from emotion_clips.core.settings import get_settings
from emotion_clips.db import session_scope
from emotion_clips.db.models import Project, RemoteMediaJob, Tenant
from emotion_clips.db.repo import get_tenant
from emotion_clips.services import remote_jobs as jobs
from test_remote_jobs import MemoryStore, Pods, configured, prepare, start, tick  # noqa: F401


def test_a_pod_that_cannot_be_prepared_fails_and_blocks_nothing(url, configured, monkeypatch):  # noqa: F811
    store, pods = MemoryStore(), Pods()
    first, second = prepare(url, store), None
    start(url, first)

    def broken(*args):
        raise ValueError("could not sign the link")

    monkeypatch.setattr(jobs, "pod_payload", broken)
    job = tick(url, first, store, pods)
    assert job.status == "failed" and "Could not prepare the GPU pod" in job.error
    assert "attempted_at" not in job.state["gpu"] and pods.created == []
    monkeypatch.undo()
    configured_again(monkeypatch)
    with session_scope(url) as s:
        tenant = get_tenant(s)
        project = s.scalar(select(Project).where(Project.tenant_id == tenant.id))
        second = jobs.create_job(s, tenant, "gs://voice-emotion/audio/b.mp3", project.id, True, store).id
    start(url, second)
    assert tick(url, second, store, pods).status == "running"  # not queued behind the failed one


def configured_again(monkeypatch):
    for key, value in {"RUNPOD_API_KEY": "k", "RUNPOD_GPU_TEMPLATE": "g", "RUNPOD_CPU_TEMPLATE": "c"}.items():
        monkeypatch.setenv("EMOTION_CLIPS_" + key, value)
    monkeypatch.setenv("EMOTION_CLIPS_RUNPOD_BOOTSTRAP", "false")
    get_settings.cache_clear()


def test_a_creation_runpod_never_shows_ends_after_a_grace_period(url, configured):  # noqa: F811
    store, pods = MemoryStore(), Pods()
    identity = prepare(url, store)
    start(url, identity)
    pods.ambiguous = True
    tick(url, identity, store, pods)
    pods.pods.clear()  # the POST's outcome is unknown and RunPod lists no such pod
    assert tick(url, identity, store, pods).status == "reconciling"
    limit = get_settings().remote_stage_timeout_seconds
    with session_scope(url) as s:  # just past the time limit: still waiting, never assume absent
        job = s.get(RemoteMediaJob, identity)
        old = datetime.now(UTC) - timedelta(seconds=limit + 60)
        job.state = {**job.state, "gpu": {**job.state["gpu"], "attempted_at": old.isoformat()}}
    assert "unresolved" in tick(url, identity, store, pods).error
    with session_scope(url) as s:  # well past it: RunPod would list it by now, so it never existed
        job = s.get(RemoteMediaJob, identity)
        old = datetime.now(UTC) - timedelta(seconds=limit + jobs.CREATION_GRACE_S + 60)
        job.state = {**job.state, "gpu": {**job.state["gpu"], "attempted_at": old.isoformat()}}
    job = tick(url, identity, store, pods)
    assert job.status == "failed" and job.state["gpu"].get("ended_at") and len(pods.created) == 1


def test_the_price_limits_apply_without_a_candidate_list(url, configured, monkeypatch):  # noqa: F811
    store, pods = MemoryStore(), Pods()
    identity = prepare(url, store)
    start(url, identity)
    gpu = get_settings().runpod_gpu_type
    pods.request = lambda *a: {
        "gpus": [{"id": gpu, "secure": True, "availability": "HIGH", "price": {"secure": 9.0}}]
    }
    job = tick(url, identity, store, pods)
    assert job.status == "failed" and "price limit" in job.error and pods.created == []


def test_a_cpu_above_its_limit_is_never_launched(url, configured):  # noqa: F811
    from test_remote_jobs import complete

    store, pods = MemoryStore(), Pods()
    identity = prepare(url, store)
    start(url, identity)
    job = tick(url, identity, store, pods)
    complete(store, job, "gpu")
    tick(url, identity, store, pods)  # the GPU result is verified and its pod ended
    cpu = get_settings().runpod_cpu_type
    pods.request = lambda *a: {"cpus": [{"id": cpu, "price": {"securePerVcpu": 5.0}}]}
    for _ in range(3):
        job = tick(url, identity, store, pods)
    assert job.status == "failed" and "CPU quote" in job.error and len(pods.created) == 1


def test_a_job_can_start_again_after_no_gpu_was_free(url, configured):  # noqa: F811
    store = MemoryStore()
    identity = prepare(url, store)
    start(url, identity)
    with session_scope(url) as s:
        job = s.get(RemoteMediaJob, identity)
        job.status, job.state = (
            "failed",
            {**job.state, "rejected_gpu_types": [get_settings().runpod_gpu_type]},
        )
    start(url, identity)
    with session_scope(url) as s:
        assert "rejected_gpu_types" not in s.get(RemoteMediaJob, identity).state


def test_the_coordinator_looks_after_every_team(url, configured, monkeypatch):  # noqa: F811
    monkeypatch.setenv("EMOTION_CLIPS_DB", url)  # the coordinator opens its own sessions
    get_settings.cache_clear()
    store, pods = MemoryStore(), Pods()
    with session_scope(url) as s:
        demo = s.scalar(select(Tenant).where(Tenant.slug == "demo"))
        project = s.scalar(select(Project).where(Project.tenant_id == demo.id))
        identity = jobs.create_job(s, demo, "gs://voice-emotion/audio/demo.mp3", project.id, True, store).id
        jobs.start_job(jobs.get_job(s, demo, identity, lock=True))
    assert jobs.reconcile_all(store, pods) == 1
    with session_scope(url) as s:
        assert s.get(RemoteMediaJob, identity).status == "running"


def test_only_recordings_from_the_shared_folder(url, configured):  # noqa: F811
    store = MemoryStore()
    with session_scope(url) as s:
        tenant = get_tenant(s)
        project = s.scalar(select(Project).where(Project.tenant_id == tenant.id))
        for elsewhere in (
            "gs://voice-emotion/system_upload/tenants/2/media/x.mp3",  # another team's upload
            "gs://voice-emotion/GPU_POC/2/1/abc/gpu/done.json",  # anyone's outputs
            "gs://voice-emotion/audio/../system_upload/x.mp3",
        ):
            with pytest.raises(UserError, match="Only recordings in"):
                jobs.create_job(s, tenant, elsewhere, project.id, True, store)


def test_paid_starts_are_for_owners_and_admins(client, configured, monkeypatch):  # noqa: F811
    store = MemoryStore()
    monkeypatch.setattr(jobs, "RemoteStorage", lambda: store)
    annotator, owner = {"X-User-Handle": "rev-a1"}, {"X-User-Handle": "rev-mk"}
    body = {"source_uri": "gs://voice-emotion/audio/test.wav", "project_id": 1}
    draft = client.post("/api/v1/remote-jobs", json=body, headers=annotator)
    assert draft.status_code == 201  # a draft costs nothing
    identity = draft.json()["id"]
    assert client.post(f"/api/v1/remote-jobs/{identity}/start", headers=annotator).status_code == 403
    assert (
        client.post(
            "/api/v1/remote-jobs/batches", json={"job_ids": [identity]}, headers=annotator
        ).status_code
        == 403
    )
    assert client.post(f"/api/v1/remote-jobs/{identity}/start", headers=owner).status_code == 200
    assert client.post(f"/api/v1/remote-jobs/{identity}/cancel", headers=annotator).status_code == 200
