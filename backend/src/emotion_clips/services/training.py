"""Database-owned training selections, checkpoint inventory and explicit evaluation requests."""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from ..core import training_runtime
from ..core.errors import UserError
from ..core.media import signed_url
from ..core.settings import get_settings
from ..dataset.records import to_record
from ..db.models import Clip, Project, Source, Speaker, Tenant, VoiceCheckpoint, VoiceTrainingJob

logger = logging.getLogger(__name__)
TERMINAL = {"completed", "failed", "cancelled", "stopped"}


def snapshot_record(clip: Clip) -> dict[str, Any]:
    """Freeze only inputs used by voice training; full annotations remain in the dataset."""
    record = to_record(clip)
    return {
        "clip_id": record["clip_id"],
        "speaker": {"speaker_id": record["speaker"]["speaker_id"]},
        "audio": {key: record["audio"][key] for key in ("sha256", "duration_seconds")},
        "transcript": {"verbatim_text": record["transcript"]["verbatim_text"]},
        "rights": {"status": record["rights"]["status"]},
        "review": {"training_eligible": record["review"]["training_eligible"]},
    }


def project(s: Session, tenant: Tenant, identity: int) -> Project:
    """Resolve project ownership before any data or storage access."""
    value = s.scalar(select(Project).where(Project.id == identity, Project.tenant_id == tenant.id))
    if value is None:
        raise UserError("Project not found in this tenant")
    return value


def get_job(s: Session, tenant: Tenant, identity: str, lock: bool = False) -> VoiceTrainingJob:
    """Resolve only an owned training or evaluation job."""
    query = (
        select(VoiceTrainingJob)
        .join(Project)
        .where(Project.tenant_id == tenant.id, VoiceTrainingJob.id == identity)
    )
    if lock:
        query = query.with_for_update()
    value = s.scalar(query)
    if value is None:
        raise UserError("Training job not found")
    return value


def list_jobs(s: Session, tenant: Tenant, project_id: int) -> list[VoiceTrainingJob]:
    """Return newest training history for one tenant-owned project."""
    project(s, tenant, project_id)
    return list(
        s.scalars(
            select(VoiceTrainingJob)
            .where(VoiceTrainingJob.project_id == project_id)
            .order_by(VoiceTrainingJob.created_at.desc())
        )
    )


def capabilities() -> dict[str, Any]:
    """Expose execution availability without exposing environment values."""
    return training_runtime.capabilities()


def catalog(s: Session, tenant: Tenant, project_id: int) -> list[dict[str, Any]]:
    """Join original recordings, eligible clips and actual completed training history."""
    project(s, tenant, project_id)
    sources = s.scalars(select(Source).where(Source.project_id == project_id).order_by(Source.seq)).all()
    clips = s.scalars(
        select(Clip)
        .join(Source)
        .where(Source.project_id == project_id, Clip.is_current, Clip.training_eligible)
        .options(selectinload(Clip.speaker))
    ).all()
    jobs = list_jobs(s, tenant, project_id)
    result = []
    for source in sources:
        rows = [c for c in clips if c.source_id == source.id]
        voices = {c.speaker_id: c.speaker for c in rows if c.speaker_id and c.speaker}
        finished = [
            j
            for j in jobs
            if j.kind == "training" and j.status == "completed" and source.id in j.spec.get("source_ids", [])
        ]
        trained = {
            (v["clip_id"], v["sha256"], v["revision"])
            for j in finished
            for v in j.spec.get("clip_snapshot", [])
            if v["source_id"] == source.id
        }
        current = {(c.id, c.wav_sha256, c.revision) for c in rows}
        status = (
            "trained"
            if current and current <= trained
            else "partly_trained"
            if finished
            else "ready"
            if rows
            else "needs_reviewed_clips"
        )
        result.append(
            {
                "id": source.id,
                "file_name": source.file_name,
                "source_uri": source.path,
                "duration_seconds": source.duration_s,
                "eligible_clips": len(rows),
                "speakers": [
                    {
                        "id": identity,
                        "name": voice.name or voice.key,
                        "eligible_clips": sum(c.speaker_id == identity for c in rows),
                        "eligible_audio_seconds": sum(c.duration_s for c in rows if c.speaker_id == identity),
                    }
                    for identity, voice in voices.items()
                ],
                "status": status,
                "trained_jobs": [j.id for j in finished],
            }
        )
    if get_settings().media_storage == "gcs":
        from .remote_jobs import recording_catalog

        known = {source.path for source in sources}
        for index, item in enumerate(recording_catalog(s, tenant, project_id), 1):
            if item["uri"] not in known:
                result.append(
                    {
                        "id": -index,
                        "file_name": item["file_name"],
                        "source_uri": item["uri"],
                        "duration_seconds": None,
                        "eligible_clips": 0,
                        "speakers": [],
                        "status": "needs_reviewed_clips",
                        "trained_jobs": [],
                    }
                )
    return result


def prepare(s: Session, tenant: Tenant, body: dict[str, Any]) -> VoiceTrainingJob:
    """Freeze eligible clips with stable speaker identities; no paid allocation."""
    proj = project(s, tenant, body["project_id"])
    ids = body["source_ids"]
    if len(ids) != len(set(ids)):
        raise UserError("Choose distinct recordings")
    sources = s.scalars(select(Source).where(Source.project_id == proj.id, Source.id.in_(ids))).all()
    if len(sources) != len(ids):
        raise UserError("Some recordings do not belong to this project")
    speaker_id = body.get("speaker_id")
    voice = None
    if speaker_id is not None:
        voice = s.scalar(select(Speaker).where(Speaker.project_id == proj.id, Speaker.id == speaker_id))
        if voice is None:
            raise UserError("Speaker not found in this project")
    query = select(Clip).where(Clip.source_id.in_(ids), Clip.is_current, Clip.training_eligible)
    if voice is not None:
        query = query.where(Clip.speaker_id == voice.id)
    rows = s.scalars(
        query.options(
            selectinload(Clip.source), selectinload(Clip.spans), selectinload(Clip.speaker)
        ).order_by(Clip.id)
    ).all()
    if not rows or set(ids) != {c.source_id for c in rows}:
        raise UserError("Each selected recording needs eligible clips for the selected training scope")
    if any(not c.speaker or c.speaker.project_id != proj.id or c.speaker_status != "confirmed" for c in rows):
        raise UserError("Every training clip needs a confirmed speaker from this project")
    texts = body["sample_texts"]
    if len(texts) != 3 or any(not t.strip() or len(t) > 500 for t in texts):
        raise UserError("Enter three sample texts of at most 500 characters")
    groups: dict[int, list[Clip]] = {}
    for clip in rows:
        assert clip.speaker_id is not None
        groups.setdefault(clip.speaker_id, []).append(clip)
    speakers = []
    references = []
    for identity, clips in sorted(groups.items()):
        person = clips[0].speaker
        assert person is not None
        candidates = [c for c in clips if 0.5 <= c.duration_s <= 10]
        reference = next((c for c in candidates if c.id == body.get("reference_clip_id")), None)
        if reference is None and body.get("reference_clip_id") and len(groups) == 1:
            raise UserError("Choose an eligible reference clip of at most ten seconds")
        reference = reference or next((c for c in candidates if c.duration_s >= 5), None)
        reference = reference or next(iter(candidates), None)
        if reference is None:
            raise UserError(
                f"{person.name or person.key} needs an eligible reference clip of at most ten seconds"
            )
        speakers.append(
            {
                "id": identity,
                "key": person.key,
                "name": person.name or person.key,
                "eligible_clips": len(clips),
                "eligible_audio_seconds": sum(c.duration_s for c in clips),
            }
        )
        references.append(
            {
                "speaker_id": identity,
                "speaker_key": person.key,
                "speaker_name": person.name or person.key,
                "reference_clip_id": reference.id,
                "reference_uid": reference.uid,
                "reference_text": reference.verbatim_text,
                "reference_uri": reference.wav_path,
            }
        )
    reference_info = references[0]
    records: list[dict[str, Any]] = []
    for clip in rows:
        if not clip.wav_path.startswith(f"gs://{get_settings().gcs_bucket}/"):
            raise UserError("Publish selected clips to private Cloud Storage before training")
        record = snapshot_record(clip)
        records.append(
            {
                "record": record,
                "audio_uri": clip.wav_path,
                "source_id": clip.source_id,
                "database_clip_id": clip.id,
                "revision": clip.revision,
            }
        )
    spec = {
        **body,
        "tenant_id": tenant.id,
        "speaker_id": speaker_id,
        "speaker_name": speakers[0]["name"]
        if len(speakers) == 1
        else f"Shared model · {len(speakers)} speakers",
        "speaker_key": speakers[0]["key"] if len(speakers) == 1 else "shared",
        "speakers": speakers,
        "speaker_references": references,
        "shared_model": speaker_id is None,
        "recording_names": [v.file_name for v in sources],
        "records": records,
        "reference_clip_id": reference_info["reference_clip_id"],
        "reference_uid": reference_info["reference_uid"],
        "reference_text": reference_info["reference_text"],
        "reference_uri": reference_info["reference_uri"],
        "audio_seconds": sum(c.duration_s for c in rows),
        "clip_snapshot": [
            {"clip_id": c.id, "source_id": c.source_id, "sha256": c.wav_sha256, "revision": c.revision}
            for c in rows
        ],
        "environment": "cloud",
    }
    spec["selection_sha256"] = hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()
    # Serialize requests for this tenant; retries return the existing pending preparation.
    s.scalar(select(Tenant).where(Tenant.id == tenant.id).with_for_update())
    existing = next(
        (
            j
            for j in list_jobs(s, tenant, proj.id)
            if j.kind == "training"
            and j.status not in TERMINAL
            and j.spec.get("selection_sha256") == spec["selection_sha256"]
        ),
        None,
    )
    if existing:
        return existing
    job = VoiceTrainingJob(
        id=uuid.uuid4().hex,
        project_id=proj.id,
        kind="training",
        status="preparing",
        spec=spec,
        state={},
        progress={"step": "Queued for dataset validation"},
    )
    s.add(job)
    s.flush()
    return job


def job_out(job: VoiceTrainingJob) -> dict[str, Any]:
    """Return display state while keeping private input manifests out of API responses."""
    spec = job.spec
    state = job.state
    progress = job.progress
    provider = state.get("provider") or {}
    return {
        "id": job.id,
        "project_id": job.project_id,
        "kind": job.kind,
        "status": job.status,
        "recording_names": spec.get("recording_names", []),
        "speaker_name": spec.get("speaker_name", ""),
        "speakers": spec.get("speakers", []),
        "clip_count": len(spec.get("clip_snapshot", [])),
        "audio_seconds": spec.get("audio_seconds", 0),
        "epochs": spec.get("epochs", 1),
        "environment": spec.get("environment", "cloud"),
        "step": progress.get("step", "Waiting for training worker"),
        "completed": progress.get("completed"),
        "total": progress.get("total"),
        "updates": progress.get("optimizer_updates", 0),
        "gpu_type": provider.get("gpu"),
        "started_at": provider.get("started_at"),
        "ended_at": provider.get("ended_at"),
        "error": job.error,
        "output_uri": state.get("output_uri"),
        "can_resume": job.kind == "training" and not spec.get("legacy", False),
        "reference_clip_id": spec.get("reference_clip_id"),
        "reference_text": spec.get("reference_text"),
        "speaker_references": spec.get("speaker_references", []),
        "samples": [
            {
                "index": i,
                "label": v.get("display_label", v.get("phase", "Sample")),
                "text": v.get("text", ""),
                "duration_seconds": v.get("duration_seconds", 0),
                "checkpoint_id": v.get("checkpoint_id"),
            }
            for i, v in enumerate(progress.get("samples", []))
        ],
        "created_at": job.created_at,
    }


def action(
    s: Session, tenant: Tenant, identity: str, action: Literal["start", "cancel", "resume"]
) -> VoiceTrainingJob:
    """Transition owned state; only start authorizes new paid training."""
    job = get_job(s, tenant, identity, lock=True)
    if action == "start":
        if job.status != "ready":
            raise UserError("Training must finish preparation before starting")
        job.status = "launch_requested"
    elif action == "cancel":
        if job.status not in TERMINAL:
            job.status = "cancelling"
    else:
        if job.spec.get("legacy"):
            raise UserError(
                "Historical pilot checkpoints support testing; recovery uses their original training tools"
            )
        if job.kind != "training" or job.status not in TERMINAL or not job.state.get("output_uri"):
            raise UserError("Only a finished training attempt with saved outputs can be resumed")
        if not s.scalar(select(VoiceCheckpoint.id).where(VoiceCheckpoint.job_id == job.id)):
            raise UserError("No verified checkpoint is available")
        spec = {**job.spec, "resume_uri": job.state["output_uri"], "resume_job_id": job.id}
        job = VoiceTrainingJob(
            id=uuid.uuid4().hex,
            project_id=job.project_id,
            kind="training",
            status="preparing",
            spec=spec,
            state={},
            progress={"step": "Preparing verified checkpoint recovery"},
        )
        s.add(job)
    job.updated_at = datetime.now(UTC)
    s.flush()
    return job


def checkpoints(s: Session, tenant: Tenant, project_id: int) -> list[dict[str, Any]]:
    """Catalog verified weights and exactly which recordings trained them."""
    jobs = {j.id: j for j in list_jobs(s, tenant, project_id)}
    values = s.scalars(
        select(VoiceCheckpoint)
        .where(VoiceCheckpoint.job_id.in_(jobs))
        .order_by(VoiceCheckpoint.created_at.desc())
    ).all()
    return [
        {
            "id": c.id,
            "job_id": c.job_id,
            "update": c.update,
            "counter_label": c.receipt.get("counter", "optimizer update"),
            "speaker_name": jobs[c.job_id].spec.get("speaker_name", ""),
            "speakers": jobs[c.job_id].spec.get("speakers", []),
            "recording_names": jobs[c.job_id].spec.get("recording_names", []),
            "source_ids": jobs[c.job_id].spec.get("source_ids", []),
            "clip_count": len(jobs[c.job_id].spec.get("clip_snapshot", [])),
            "audio_seconds": jobs[c.job_id].spec.get("audio_seconds", 0),
            "base_model": "IndicF5",
            "adapter_uri": c.adapter_uri,
            "optimizer_available": bool(c.optimizer_uri),
            "verified": bool(c.receipt.get("verified")),
            "created_at": c.created_at,
        }
        for c in values
    ]


def evaluate(
    s: Session,
    tenant: Tenant,
    ids: list[str],
    environment: str,
    texts: list[str],
    speaker_id: int | None = None,
) -> VoiceTrainingJob:
    """Queue matched inference for selected same-speaker checkpoints; never retrain."""
    if len(ids) != len(set(ids)) or any(not t.strip() or len(t) > 500 for t in texts):
        raise UserError("Choose distinct checkpoints and nonempty test texts")
    rows = s.scalars(
        select(VoiceCheckpoint)
        .join(VoiceTrainingJob)
        .join(Project)
        .where(Project.tenant_id == tenant.id, VoiceCheckpoint.id.in_(ids))
    ).all()
    if len(rows) != len(ids):
        raise UserError("Checkpoint not found in this tenant")
    jobs = [get_job(s, tenant, c.job_id) for c in rows]
    if len({j.project_id for j in jobs}) != 1:
        raise UserError("Compare checkpoints from the same project")
    available = [{v["id"] for v in j.spec.get("speakers", [])} or {j.spec.get("speaker_id")} for j in jobs]
    common = set.intersection(*available)
    if speaker_id is None:
        if len(common) != 1 or None in common:
            raise UserError("Choose a reference speaker shared by all selected checkpoints")
        speaker_id = next(iter(common))
    if speaker_id not in common:
        raise UserError("The reference speaker must be present in every selected checkpoint")
    caps = capabilities()
    if not caps[environment + "_available"]:
        raise UserError(caps[environment + "_reason"])
    source = jobs[0]
    selection = hashlib.sha256(
        json.dumps([sorted(ids), environment, texts, speaker_id], ensure_ascii=False).encode()
    ).hexdigest()
    s.scalar(select(Tenant).where(Tenant.id == tenant.id).with_for_update())
    for pending in list_jobs(s, tenant, source.project_id):
        if pending.status not in TERMINAL and pending.spec.get("evaluation_selection") == selection:
            return pending
    reference = next(
        (v for v in source.spec.get("speaker_references", []) if v["speaker_id"] == speaker_id), None
    )
    spec = {
        "evaluation_selection": selection,
        **source.spec,
        "environment": environment,
        "sample_texts": texts,
        "speaker_id": speaker_id,
        **(
            {**reference, "speaker_key": reference["speaker_key"], "speaker_name": reference["speaker_name"]}
            if reference
            else {}
        ),
        "evaluation_checkpoints": [
            {
                "id": c.id,
                "update": c.update,
                "adapter_uri": c.adapter_uri,
                "sha256": c.adapter_sha256,
                "receipt": c.receipt,
                "training_uri": j.state.get("output_uri"),
            }
            for c, j in zip(rows, jobs, strict=True)
        ],
    }
    job = VoiceTrainingJob(
        id=uuid.uuid4().hex,
        project_id=source.project_id,
        kind="evaluation",
        status="evaluation_requested",
        spec=spec,
        state={},
        progress={"step": "Queued for checkpoint comparison"},
    )
    s.add(job)
    s.flush()
    return job


def sample_path(s: Session, tenant: Tenant, job_id: str, index: int) -> str:
    """Resolve only registered output media for a tenant-owned job."""
    job = get_job(s, tenant, job_id)
    samples = job.progress.get("samples", [])
    if index < 0 or index >= len(samples):
        raise UserError("Sample not found")
    name = samples[index]["path"]
    from pathlib import PurePosixPath

    if PurePosixPath(name).is_absolute() or ".." in PurePosixPath(name).parts:
        raise UserError("Invalid sample path")
    if job.spec.get("environment") == "local":
        return str(training_runtime.directory(job.id) / "local-results" / name)
    return signed_url(job.state["output_uri"].rstrip("/") + "/" + name)
