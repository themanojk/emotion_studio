"""Remote job dashboard endpoints; only explicit Start authorizes paid provisioning."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Header
from pydantic import BaseModel, Field
from sqlalchemy import select

from ..core.settings import get_settings
from ..db.models import Project, RemoteMediaJob
from ..services import remote_jobs as svc
from ..services.clips import require_writer
from ..services.library import _owner_or_admin as owner_or_admin
from . import auth
from .deps import SessionDep

router = APIRouter(prefix="/api/v1/remote-jobs", tags=["remote processing"])
UserHandle = Annotated[str | None, Header(alias="X-User-Handle")]


class RemoteJobCreate(BaseModel):
    source_uri: str = Field(min_length=6, max_length=2048)
    project_id: int = Field(gt=0)
    authorized_media: bool = True


class RemoteBatchCreate(BaseModel):
    job_ids: list[str] = Field(min_length=1, max_length=50)


class RemoteProgress(BaseModel):
    step: str = "Waiting"
    completed: float | None = None
    total: float | None = None
    unit: str = ""
    elapsed_seconds: float = 0
    updated_at: str | None = None
    processed_audio_ms: int | None = None
    selected_audio_ms: int | None = None
    duration_ms: int | None = None
    total_clips: int | None = None
    completed_clips: int | None = None
    analyzed_audio_ms: int | None = None
    step_elapsed_seconds: float = 0
    active_workers: int = 0
    active_uploads: int = 0
    upload_worker_limit: int = 0
    worker_limit: int = 0
    cpu_cores_used: float | None = None
    cpu_capacity_cores: float | None = None
    cpu_utilization_percent: float | None = None
    cpu_average_cores_used: float | None = None
    cpu_peak_cores_used: float | None = None
    memory_bytes: int | None = None
    memory_limit_bytes: int | None = None
    memory_peak_bytes: int | None = None
    memory_working_set_bytes: int | None = None
    memory_peak_working_set_bytes: int | None = None
    metrics_source: str | None = None
    current_recording: str | None = None
    batch_completed: int | None = None
    batch_total: int | None = None


class RemoteStep(BaseModel):
    stage: str
    attempt: int
    name: str
    status: str
    started_at: str
    ended_at: str | None = None
    elapsed_seconds: float = 0
    completed: float | None = None
    total: float | None = None
    unit: str = ""


class RemoteJobOut(BaseModel):
    id: str
    project_id: int
    source_uri: str
    output_uri: str
    status: str
    stage: str
    provider_status: str | None
    gpu_type: str | None
    stage_hourly_usd: float | None
    gpu_seconds: float
    cpu_seconds: float
    error: str | None
    progress: RemoteProgress
    created_at: datetime
    updated_at: datetime
    timeline: list[RemoteStep] = Field(default_factory=list)
    gpu_status: str = "pending"
    cpu_status: str = "pending"
    allocated_cpu_cores: int = 0
    configured_cpu_workers: int = 0
    auto_stop_at: str | None = None
    recording_count: int = 1
    batch_parent: str | None = None


class RemoteProjectOption(BaseModel):
    id: int
    name: str


class RemoteRecording(BaseModel):
    uri: str
    file_name: str
    size_bytes: int
    generation: int
    status: str
    job_id: str | None = None
    output_uri: str | None = None
    batch_parent: str | None = None


class RemoteConfiguration(BaseModel):
    blockers: list[str]
    projects: list[RemoteProjectOption]
    gpu_candidates: list[str]
    cpu_cores: int
    cpu_type: str
    gpu_max_hourly_usd: float
    cpu_max_hourly_usd: float
    stage_timeout_seconds: int


def job_out(job: RemoteMediaJob) -> RemoteJobOut:
    stage = job.state.get("stage", "gpu")
    history = job.state.get("history", [])
    times = {
        kind: svc.elapsed_seconds(job.state.get(kind, {}))
        + sum(svc.elapsed_seconds(item) for item in history if item["stage"] == kind)
        for kind in ("gpu", "cpu")
    }
    timeline = []
    for item in [*history, *({"stage": kind, **job.state.get(kind, {})} for kind in ("gpu", "cpu"))]:
        if item.get("attempted_at"):
            end = item.get("started_at") or item.get("ended_at")
            elapsed = (datetime.fromisoformat(end) if end else datetime.now(UTC)) - datetime.fromisoformat(
                item["attempted_at"]
            )
            timeline.append(
                RemoteStep(
                    stage=item["stage"],
                    attempt=item.get("attempt", 1),
                    name="Allocating compute",
                    status="completed" if item.get("pod_id") else ("stopped" if end else "running"),
                    started_at=item["attempted_at"],
                    ended_at=end,
                    elapsed_seconds=max(0, elapsed.total_seconds()),
                )
            )
        for step in item.get("steps", []):
            value = dict(step)
            # A last heartbeat can still say running when a pod failed or was cancelled.
            if item.get("ended_at") and value.get("status") == "running":
                value["status"] = "completed" if item.get("verified") else "stopped"
                value["ended_at"] = item["ended_at"]
            timeline.append(RemoteStep(stage=item["stage"], attempt=item.get("attempt", 1), **value))
        if item.get("termination_requested_at"):
            end = item.get("ended_at")
            elapsed = (datetime.fromisoformat(end) if end else datetime.now(UTC)) - datetime.fromisoformat(
                item["termination_requested_at"]
            )
            timeline.append(
                RemoteStep(
                    stage=item["stage"],
                    attempt=item.get("attempt", 1),
                    name="Releasing compute",
                    status="completed" if end else "running",
                    started_at=item["termination_requested_at"],
                    ended_at=end,
                    elapsed_seconds=max(0, elapsed.total_seconds()),
                )
            )

    def stage_status(kind: str) -> str:
        details = job.state.get(kind, {})
        if details.get("verified"):
            return (
                "complete · compute released" if details.get("ended_at") else "complete · releasing compute"
            )
        if details.get("ended_at"):
            return "stopped"
        return "allocated" if details.get("pod_id") else "pending"

    return RemoteJobOut(
        id=job.id,
        project_id=job.project_id,
        source_uri=job.spec.get("source", {}).get("uri", "Shared processing session"),
        output_uri=job.spec["output_uri"],
        status=job.status,
        stage=stage,
        provider_status=(
            "TERMINATED"
            if job.state.get(stage, {}).get("ended_at") and job.state.get(stage, {}).get("pod_id")
            else job.state.get(stage, {}).get("provider_status")
        ),
        gpu_type=job.state.get("gpu", {}).get("gpu_type"),
        stage_hourly_usd=job.state.get(stage, {}).get("quoted_hourly_usd"),
        gpu_seconds=times["gpu"],
        cpu_seconds=times["cpu"],
        error=job.error,
        progress=RemoteProgress.model_validate(job.progress),
        created_at=job.created_at,
        updated_at=job.updated_at,
        timeline=timeline,
        gpu_status=stage_status("gpu"),
        cpu_status=stage_status("cpu"),
        allocated_cpu_cores=job.state.get("cpu", {}).get("allocated_cores", 0),
        configured_cpu_workers=job.spec.get("options", {}).get("cpu_workers", 0),
        auto_stop_at=job.state.get(stage, {}).get("stop_at"),
        recording_count=len(job.spec.get("recordings", [])) or 1,
        batch_parent=job.state.get("batch_parent"),
    )


class MachineStep(BaseModel):
    name: str
    started_at: str | None = None
    ended_at: str | None = None


class MachineItem(BaseModel):
    """A recording in a shared machine's queue."""

    seq: int
    run_id: int | None = None
    source_id: int | None = None
    file_name: str
    state: str = Field(description="waiting, working, done, failed, cancelled or not reached")
    step: str | None = Field(None, description="what the machine is doing for it now, or why it failed")
    queued_at: str | None = None
    started_at: str | None = None
    ended_at: str | None = None


class Machine(BaseModel):
    """A shared GPU or CPU machine that works through the Library's remote jobs in turn."""

    id: str
    stage: str
    phase: str = Field(description="starting, installing, working, idle, stopping, stopped or failed")
    machine: str | None = Field(None, description="the GPU type, or its CPU cores")
    jobs_at_once: int
    analysis: bool = Field(False, description="a CPU machine that analyses too (Remote CPU jobs)")
    requested_at: str | None = None
    ready_at: str | None = Field(None, description="when it finished setting up and began its queue")
    ended_at: str | None = None
    seconds: int = Field(description="how long it has been (or was) rented")
    hourly_usd: float | None = None
    cost_usd: float = Field(description="an estimate: time rented × the quoted hourly price")
    setup: list[MachineStep]
    stops_at: str | None = Field(None, description="idle: when it stops unless more work arrives")
    error: str | None = None
    items: list[MachineItem]


@router.get("/machines", response_model=list[Machine])
def list_machines(s: SessionDep, tenant: str | None = None) -> list[Machine]:
    """The shared machines working now or stopped in the last half hour, with their queues."""
    from ..services.remote_lanes import machines

    return [Machine.model_validate(m) for m in machines(s, auth.tenant(s, tenant))]


@router.get("/configuration", response_model=RemoteConfiguration)
def configuration(s: SessionDep, tenant: str | None = None) -> RemoteConfiguration:
    organization = auth.tenant(s, tenant)
    projects = s.scalars(select(Project).where(Project.tenant_id == organization.id).order_by(Project.id))
    settings = get_settings()
    return RemoteConfiguration(
        blockers=svc.configuration_blockers(),
        projects=[RemoteProjectOption(id=p.id, name=p.name) for p in projects],
        gpu_candidates=settings.runpod_gpu_candidates or [settings.runpod_gpu_type],
        cpu_cores=settings.runpod_cpu_cores,
        cpu_type=settings.runpod_cpu_type,
        gpu_max_hourly_usd=settings.runpod_max_gpu_hourly_usd,
        cpu_max_hourly_usd=settings.runpod_max_cpu_hourly_usd,
        stage_timeout_seconds=settings.remote_stage_timeout_seconds,
    )


@router.get("/recordings", response_model=list[RemoteRecording])
def recordings(s: SessionDep, project_id: int, tenant: str | None = None) -> list[RemoteRecording]:
    organization = auth.tenant(s, tenant)
    return [
        RemoteRecording.model_validate(item) for item in svc.recording_catalog(s, organization, project_id)
    ]


@router.post("/batches", response_model=RemoteJobOut, status_code=201)
def create_batch(
    body: RemoteBatchCreate, s: SessionDep, x_user: UserHandle = None, tenant: str | None = None
) -> RemoteJobOut:
    organization = auth.tenant(s, tenant)
    owner_or_admin(auth.user(s, organization, x_user))  # spends money
    return job_out(svc.create_batch(s, organization, body.job_ids))


@router.post("/{job_id}/reprocess", response_model=RemoteJobOut, status_code=201)
def reprocess_job(
    job_id: str, s: SessionDep, x_user: UserHandle = None, tenant: str | None = None
) -> RemoteJobOut:
    organization = auth.tenant(s, tenant)
    owner_or_admin(auth.user(s, organization, x_user))  # spends money
    return job_out(svc.reprocess_job(s, organization, job_id))


@router.get("", response_model=list[RemoteJobOut])
def list_jobs(s: SessionDep, tenant: str | None = None) -> list[RemoteJobOut]:
    organization = auth.tenant(s, tenant)
    jobs = s.scalars(
        select(RemoteMediaJob)
        .join(Project)
        .where(Project.tenant_id == organization.id)
        .order_by(RemoteMediaJob.created_at.desc())
        .limit(100)
    )
    return [job_out(job) for job in jobs if not job.state.get("lane")]  # not the shared machines


@router.post("", response_model=RemoteJobOut, status_code=201)
def create_job(
    body: RemoteJobCreate, s: SessionDep, x_user: UserHandle = None, tenant: str | None = None
) -> RemoteJobOut:
    organization = auth.tenant(s, tenant)
    require_writer(auth.user(s, organization, x_user))
    return job_out(svc.create_job(s, organization, body.source_uri, body.project_id, body.authorized_media))


@router.post("/{job_id}/start", response_model=RemoteJobOut)
def start_job(
    job_id: str, s: SessionDep, x_user: UserHandle = None, tenant: str | None = None
) -> RemoteJobOut:
    organization = auth.tenant(s, tenant)
    owner_or_admin(auth.user(s, organization, x_user))  # spends money
    job = svc.get_job(s, organization, job_id, lock=True)
    svc.start_job(job)
    s.flush()
    return job_out(job)


@router.post("/{job_id}/cancel", response_model=RemoteJobOut)
def cancel_job(
    job_id: str, s: SessionDep, x_user: UserHandle = None, tenant: str | None = None
) -> RemoteJobOut:
    organization = auth.tenant(s, tenant)
    require_writer(auth.user(s, organization, x_user))
    job = svc.get_job(s, organization, job_id, lock=True)
    svc.cancel_job(job)
    if job.status == "cancelled" and job.state.get("members"):
        svc.sync_batch_members(s, organization, job)
    s.flush()
    return job_out(job)
