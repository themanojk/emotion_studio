"""Training selection, tenant isolation and lifecycle tests without models or paid compute."""

import uuid
from datetime import UTC, datetime
from unittest.mock import Mock

import pytest
from sqlalchemy import select

from emotion_clips.core.errors import UserError
from emotion_clips.db import session_scope
from emotion_clips.db.models import Clip, Project, Source, Speaker, VoiceCheckpoint, VoiceTrainingJob
from emotion_clips.db.repo import get_tenant
from emotion_clips.services import training as svc
from emotion_clips.services import training_coordinator as coordinator


def seed_data(url):
    with session_scope(url) as s:
        tenant = get_tenant(s)
        project = s.scalar(select(Project).where(Project.tenant_id == tenant.id))
        if project is None:
            project = Project(tenant_id=tenant.id, name="default")
            s.add(project)
            s.flush()
        speaker = Speaker(project_id=project.id, key="voice-test", name="Test voice")
        s.add(speaker)
        s.flush()
        ids = []
        clips = []
        for n in (1, 2):
            source = Source(
                project_id=project.id,
                seq=n,
                sha256=str(n) * 64,
                file_name=f"recording-{n}.mp3",
                path=f"gs://voice-emotion/audio/{n}.mp3",
                rights_status="approved",
            )
            s.add(source)
            s.flush()
            ids.append(source.id)
            clip = Clip(
                source_id=source.id,
                uid=f"clip-{n}",
                seq=1,
                start_s=0,
                end_s=6,
                duration_s=6,
                wav_path=f"gs://voice-emotion/system_upload/clips/{n}.wav",
                wav_sha256=str(n) * 64,
                wav_sample_rate=24000,
                wav_channels=1,
                wav_bit_depth=16,
                speaker_id=speaker.id,
                speaker_status="confirmed",
                verbatim_text="Verified test sentence",
                model_text="Verified test sentence",
                rights_status="approved",
                training_eligible=True,
                review_status="approved",
            )
            s.add(clip)
            s.flush()
            clips.append(clip.id)
        return {
            "project_id": project.id,
            "source_ids": ids,
            "speaker_id": speaker.id,
            "sample_texts": ["First sentence", "Second sentence", "Third sentence"],
            "epochs": 1,
            "batch_size": 4,
            "checkpoint_every": 100,
        }, clips


def test_prepare_multiple_sources_freezes_inputs_without_compute(client, url):
    body, clips = seed_data(url)
    response = client.post("/api/v1/training/jobs", json=body)
    assert response.status_code == 201, response.text
    job = response.json()
    assert job["status"] == "preparing" and job["clip_count"] == 2
    assert len(job["recording_names"]) == 2 and job["reference_clip_id"] == clips[0]
    again = client.post("/api/v1/training/jobs", json=body).json()
    assert again["id"] == job["id"]
    assert client.post(f"/api/v1/training/jobs/{job['id']}/start").status_code == 422
    with session_scope(url) as s:
        saved = s.get(VoiceTrainingJob, job["id"])
        assert saved.state == {}
        assert saved.spec["records"][0]["audio_uri"].startswith("gs://")
        assert saved.spec["records"][0]["record"]["transcript"]["verbatim_text"] == "Verified test sentence"
    assert client.get("/api/v1/training/jobs", params={"project_id": 999}).status_code == 422


def test_trained_status_tracks_completion_and_changed_clip_revision(url):
    body, clips = seed_data(url)
    with session_scope(url) as s:
        tenant = get_tenant(s)
        job = svc.prepare(s, tenant, body)
        assert {r["status"] for r in svc.catalog(s, tenant, body["project_id"])} == {"ready"}
        job.status = "completed"
        assert {r["status"] for r in svc.catalog(s, tenant, body["project_id"])} == {"trained"}
        s.get(Clip, clips[0]).revision += 1
        assert svc.catalog(s, tenant, body["project_id"])[0]["status"] == "partly_trained"
        new = svc.prepare(s, tenant, body)
        assert new.id != job.id


@pytest.mark.parametrize(
    "change", ["missing_source", "duplicate", "wrong_speaker", "no_eligible", "reference"]
)
def test_invalid_selections_are_rejected(url, change):
    body, clips = seed_data(url)
    with session_scope(url) as s:
        if change == "missing_source":
            body["source_ids"].append(999)
        if change == "duplicate":
            body["source_ids"].append(body["source_ids"][0])
        if change == "wrong_speaker":
            body["speaker_id"] = 999
        if change == "no_eligible":
            s.get(Clip, clips[0]).training_eligible = False
        if change == "reference":
            body["reference_clip_id"] = 999
        with pytest.raises(UserError):
            svc.prepare(s, get_tenant(s), body)


def test_explicit_start_cancel_and_verified_resume(url):
    body, _ = seed_data(url)
    with session_scope(url) as s:
        tenant = get_tenant(s)
        job = svc.prepare(s, tenant, body)
        job.status = "ready"
        svc.action(s, tenant, job.id, "start")
        assert job.status == "launch_requested"
        with pytest.raises(UserError):
            svc.action(s, tenant, job.id, "start")
        svc.action(s, tenant, job.id, "cancel")
        assert job.status == "cancelling"
        job.status = "failed"
        job.state = {"output_uri": "gs://voice-emotion/GPU_POC/training/indicf5-pilot/old"}
        with pytest.raises(UserError):
            svc.action(s, tenant, job.id, "resume")
        s.add(
            VoiceCheckpoint(
                id=uuid.uuid4().hex,
                job_id=job.id,
                update=1,
                adapter_uri="gs://voice-emotion/a",
                adapter_sha256="a" * 64,
                receipt={"verified": True},
            )
        )
        s.flush()
        new = svc.action(s, tenant, job.id, "resume")
        assert new.id != job.id and new.status == "preparing"
        assert new.spec["resume_uri"] == job.state["output_uri"]


def test_checkpoint_catalog_and_explicit_local_or_cloud_evaluation(client, url, monkeypatch):
    body, _ = seed_data(url)
    with session_scope(url) as s:
        job = svc.prepare(s, get_tenant(s), body)
        job.status = "completed"
        job.state = {"output_uri": "gs://voice-emotion/GPU_POC/job"}
        ids = []
        for update in (1, 2):
            identity = uuid.uuid4().hex
            ids.append(identity)
            s.add(
                VoiceCheckpoint(
                    id=identity,
                    job_id=job.id,
                    update=update,
                    adapter_uri=f"gs://voice-emotion/GPU_POC/{update}",
                    adapter_sha256="a" * 64,
                    receipt={"verified": True},
                )
            )
    catalog = client.get("/api/v1/training/checkpoints", params={"project_id": body["project_id"]}).json()
    assert len(catalog) == 2 and catalog[0]["clip_count"] == 2 and len(catalog[0]["recording_names"]) == 2
    monkeypatch.setattr(svc, "capabilities", lambda: {"local_available": True, "cloud_available": True})
    for environment in ("local", "cloud"):
        response = client.post(
            "/api/v1/training/evaluations",
            json={
                "checkpoint_ids": ids,
                "environment": environment,
                "texts": ["A matched comparison sentence"],
            },
        )
        assert response.status_code == 201, response.text
        assert response.json()["kind"] == "evaluation" and response.json()["status"] == "evaluation_requested"
    assert (
        client.post(
            "/api/v1/training/evaluations",
            json={"checkpoint_ids": ["not-owned"], "environment": "cloud", "texts": ["text"]},
        ).status_code
        == 422
    )


def test_prepare_completion_never_auto_launches_training(url, monkeypatch):
    body, _ = seed_data(url)
    start = Mock(return_value=1)
    monkeypatch.setattr(coordinator.runtime, "start", start)
    monkeypatch.setattr(coordinator.runtime, "process_alive", lambda *_: False)
    monkeypatch.setattr(
        coordinator.runtime,
        "read_state",
        lambda _, name: (
            {"ok": True}
            if name == "operation-result.json"
            else {"status": "prepared", "worker": {"step": "Ready"}}
        ),
    )
    with session_scope(url) as s:
        job = svc.prepare(s, get_tenant(s), body)
        job.state = {"operation": {"pid": 1, "action": "prepare"}}
        coordinator.reconcile(s, job)
        assert job.status == "ready"
        start.assert_not_called()


def test_cancel_during_launch_is_not_lost(url, monkeypatch):
    body, _ = seed_data(url)
    start = Mock(return_value=2)
    monkeypatch.setattr(coordinator.runtime, "start", start)
    monkeypatch.setattr(coordinator.runtime, "process_alive", lambda *_: False)
    monkeypatch.setattr(
        coordinator.runtime,
        "read_state",
        lambda _, name: (
            {"ok": True}
            if name == "operation-result.json"
            else {"status": "running", "provider": {"id": "owned"}}
        ),
    )
    with session_scope(url) as s:
        job = svc.prepare(s, get_tenant(s), body)
        job.status = "cancelling"
        job.state = {"operation": {"pid": 1, "action": "launch"}}
        coordinator.reconcile(s, job)
        assert job.status == "cancelling" and start.call_args.args[1] == "cancel"


def test_live_operation_keeps_progress_and_can_cancel_local_work(url, monkeypatch):
    body, _ = seed_data(url)
    stop = Mock()
    alive = Mock(side_effect=[True, False])
    monkeypatch.setattr(coordinator.runtime, "process_alive", alive)
    monkeypatch.setattr(coordinator.runtime, "stop_process", stop)
    monkeypatch.setattr(
        coordinator.runtime,
        "read_state",
        lambda *_: {"worker": {"step": "Downloading clips", "completed": 25, "total": 100}},
    )
    with session_scope(url) as s:
        job = svc.prepare(s, get_tenant(s), body)
        job.status = "cancelling"
        job.state = {
            "operation": {"pid": 1, "action": "prepare", "started_at": datetime.now(UTC).isoformat()}
        }
        coordinator.reconcile(s, job)
        assert job.status == "cancelled"
        stop.assert_called_once()
        assert job.progress["completed"] == 25


def test_sample_routes_are_owned_and_reject_path_traversal(client, url):
    body, _ = seed_data(url)
    with session_scope(url) as s:
        job = svc.prepare(s, get_tenant(s), body)
        identity = job.id
        job.progress = {"samples": [{"path": "../secret"}]}
    assert client.get(f"/api/v1/training/jobs/{identity}/samples/0").status_code == 422
    assert client.get(f"/api/v1/training/jobs/{identity}/samples/999").status_code == 422
    assert client.get("/api/v1/training/jobs/not-owned/samples/0").status_code == 422


@pytest.mark.parametrize(
    "action,status,ok,next_status,next_action",
    [
        ("launch", "launch_requested", True, "running", "sync"),
        ("prepare", "evaluation_requested", True, "evaluation_launch_requested", "launch"),
        ("local-evaluation", "running", True, "completed", None),
        ("prepare", "preparing", False, "failed", None),
        ("sync", "running", False, "running", None),
        ("launch", "launch_requested", False, "running", None),
    ],
)
def test_operation_completion_and_uncertain_launch(
    url, monkeypatch, action, status, ok, next_status, next_action
):
    body, _ = seed_data(url)
    start = Mock(return_value=42)
    monkeypatch.setattr(coordinator.runtime, "start", start)
    monkeypatch.setattr(coordinator.runtime, "process_alive", lambda *_: False)

    def read(_, name):
        if name == "operation-result.json":
            return {"ok": ok}
        if name == "launch.json":
            return {"attempted_at": "saved"}
        return {}

    monkeypatch.setattr(coordinator.runtime, "read_state", read)
    with session_scope(url) as s:
        job = svc.prepare(s, get_tenant(s), body)
        job.status = status
        if status == "evaluation_requested":
            job.kind = "evaluation"
        job.state = {"operation": {"pid": 1, "action": action}}
        coordinator.reconcile(s, job)
        assert job.status == next_status
        if next_action:
            assert start.call_args.args[1] == next_action
        else:
            start.assert_not_called()


def test_checkpoint_snapshot_import_once_and_failed_status(url):
    body, _ = seed_data(url)
    with session_scope(url) as s:
        job = svc.prepare(s, get_tenant(s), body)
        receipt = {
            "update": 10,
            "verified": True,
            "adapter": {"path": "checkpoints/a.safetensors", "sha256": "a" * 64},
            "optimizer": {"path": "checkpoints/a.state.pt"},
        }
        value = {
            "status": "failed",
            "output_uri": "gs://voice-emotion/job",
            "receipts": [receipt],
            "worker": {"step": "Failed"},
        }
        coordinator._save_snapshot(s, job, value)
        s.flush()
        coordinator._save_snapshot(s, job, value)
        assert len(s.scalars(select(VoiceCheckpoint).where(VoiceCheckpoint.job_id == job.id)).all()) == 1
        assert job.status == "failed" and job.error


def test_runtime_validates_paths_probe_and_process_ownership(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from emotion_clips.core import training_runtime as rt

    monkeypatch.setattr(rt, "get_settings", lambda: SimpleNamespace(training_runtime=tmp_path))
    with pytest.raises(UserError):
        rt.directory("../outside")
    with pytest.raises(UserError):
        rt.read_state("a" * 32, ".env")
    assert rt.read_state("a" * 32, "app-state.json") == {}
    monkeypatch.setattr(rt.os, "waitpid", Mock(side_effect=ChildProcessError))
    monkeypatch.setattr(
        rt.subprocess, "run", Mock(return_value=SimpleNamespace(returncode=0, stdout="unrelated app"))
    )
    kill = Mock()
    monkeypatch.setattr(rt.os, "killpg", kill)
    rt.stop_process(123, "a" * 32)
    kill.assert_not_called()
    monkeypatch.setattr(
        rt.subprocess,
        "run",
        Mock(return_value=SimpleNamespace(returncode=0, stdout=f"app_bridge.py {tmp_path / ('a' * 32)}")),
    )
    rt.stop_process(123, "a" * 32)
    kill.assert_called_once()
    rt._local_dependencies.cache_clear()
    assert rt._local_dependencies("python", 1)


def test_shared_processing_session_does_not_break_training_catalog(client, url, monkeypatch):
    from emotion_clips.core.settings import get_settings
    from emotion_clips.db.models import RemoteMediaJob
    from emotion_clips.services import remote_jobs

    body, _ = seed_data(url)
    with session_scope(url) as s:
        s.add(
            RemoteMediaJob(
                id=uuid.uuid4().hex,
                project_id=body["project_id"],
                request_key=uuid.uuid4().hex,
                status="completed",
                spec={"output_uri": "gs://voice-emotion/GPU_POC/shared"},
                state={"lane": "cpu"},
                progress={},
            )
        )
    monkeypatch.setenv("EMOTION_CLIPS_MEDIA_STORAGE", "gcs")
    get_settings.cache_clear()
    store = Mock()
    store.recordings.return_value = [
        {"uri": "gs://voice-emotion/audio/new.mp3", "file_name": "new.mp3", "generation": 1, "size_bytes": 1}
    ]
    monkeypatch.setattr(remote_jobs, "RemoteStorage", lambda: store)
    response = client.get("/api/v1/training/recordings", params={"project_id": body["project_id"]})
    assert response.status_code == 200, response.text
    assert any(row["file_name"] == "new.mp3" for row in response.json())
    response = client.get("/api/v1/remote-jobs")
    assert response.status_code == 200, response.text
    assert response.json() == []  # Shared machines now have their own catalog on main.


def test_catalog_duration_counts_only_current_eligible_clips_for_voice(client, url):
    body, clips = seed_data(url)
    with session_scope(url) as s:
        s.get(Source, body["source_ids"][0]).duration_s = 7200
        s.get(Clip, clips[1]).training_eligible = False
    response = client.get("/api/v1/training/recordings", params={"project_id": body["project_id"]})
    assert response.status_code == 200
    recordings = {row["id"]: row for row in response.json()}
    voice = recordings[body["source_ids"][0]]["speakers"][0]
    assert voice["eligible_audio_seconds"] == 6
    assert voice["eligible_clips"] == 1
    assert recordings[body["source_ids"][1]]["speakers"] == []


def test_only_owners_and_admins_can_start_paid_training_or_evaluation(client, url, monkeypatch):
    from types import SimpleNamespace

    from emotion_clips.api import auth

    body, _ = seed_data(url)
    monkeypatch.setattr(auth, "user", lambda *args: SimpleNamespace(role="annotator", handle="reviewer"))
    job = client.post("/api/v1/training/jobs", json=body)
    assert job.status_code == 201
    assert client.post(f"/api/v1/training/jobs/{job.json()['id']}/start").status_code == 403
    response = client.post(
        "/api/v1/training/evaluations",
        json={
            "checkpoint_ids": ["c" * 32],
            "environment": "cloud",
            "texts": ["Test sentence"],
        },
    )
    assert response.status_code == 403


def test_shared_training_keeps_speakers_across_recordings(client, url):
    body, clips = seed_data(url)
    body.pop("speaker_id")
    with session_scope(url) as s:
        voice = Speaker(project_id=body["project_id"], key="voice-two", name="Second voice")
        s.add(voice)
        s.flush()
        s.get(Clip, clips[1]).speaker_id = voice.id
    response = client.post("/api/v1/training/jobs", json=body)
    assert response.status_code == 201, response.text
    result = response.json()
    assert result["clip_count"] == 2
    assert len(result["speakers"]) == 2
    with session_scope(url) as s:
        job = s.get(VoiceTrainingJob, result["id"])
        assert job.spec["shared_model"] is True
        assert {r["record"]["speaker"]["speaker_id"] for r in job.spec["records"]} == {
            "voice-test",
            "voice-two",
        }
        assert len(job.spec["speaker_references"]) == 2
        assert job.state == {}  # preparation has not started paid compute
        job.status = "completed"
        assert all(r["status"] == "trained" for r in svc.catalog(s, get_tenant(s), body["project_id"]))


def test_shared_training_rejects_unconfirmed_speaker(client, url):
    body, clips = seed_data(url)
    body.pop("speaker_id")
    with session_scope(url) as s:
        s.get(Clip, clips[1]).speaker_status = "unreviewed"
    response = client.post("/api/v1/training/jobs", json=body)
    assert response.status_code == 422
    assert "confirmed speaker" in response.text


def test_shared_checkpoint_evaluation_uses_chosen_reference(url, monkeypatch):
    body, clips = seed_data(url)
    body.pop("speaker_id")
    monkeypatch.setattr(svc, "capabilities", lambda: {"cloud_available": True})
    with session_scope(url) as s:
        tenant = get_tenant(s)
        other = Speaker(project_id=body["project_id"], key="voice-other", name="Other")
        s.add(other)
        s.flush()
        s.get(Clip, clips[1]).speaker_id = other.id
        job = svc.prepare(s, tenant, body)
        job.status = "completed"
        job.state = {"output_uri": "gs://voice-emotion/GPU_POC/test"}
        checkpoint = VoiceCheckpoint(
            id=uuid.uuid4().hex,
            job_id=job.id,
            update=1,
            adapter_uri="gs://voice-emotion/GPU_POC/test/checkpoints/update-00000001.safetensors",
            adapter_sha256="a" * 64,
            receipt={"verified": True},
        )
        s.add(checkpoint)
        s.flush()
        with pytest.raises(UserError, match="Choose a reference speaker"):
            svc.evaluate(s, tenant, [checkpoint.id], "cloud", ["Test"])
        with pytest.raises(UserError, match="present in every"):
            svc.evaluate(s, tenant, [checkpoint.id], "cloud", ["Test"], 9999)
        test = svc.evaluate(s, tenant, [checkpoint.id], "cloud", ["Test"], other.id)
        assert test.spec["reference_clip_id"] == clips[1]
        assert test.spec["speaker_key"] == "voice-other"
        assert test.spec["speaker_name"] == "Other"
        assert test.state == {}
