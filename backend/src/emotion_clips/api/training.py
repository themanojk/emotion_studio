"""Training inside Remote Processing; paid start and evaluation are explicit actions."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Header
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import BaseModel, Field

from ..services import training as svc
from ..services.clips import require_writer
from ..services.library import _owner_or_admin as owner_or_admin
from . import auth
from .deps import SessionDep

router = APIRouter(prefix="/api/v1/training", tags=["voice training"])
UserHandle = Annotated[str | None, Header(alias="X-User-Handle")]


class TrainingSpeaker(BaseModel):
    id: int
    name: str
    eligible_clips: int
    eligible_audio_seconds: float


class TrainingRecording(BaseModel):
    id: int
    file_name: str
    source_uri: str | None
    duration_seconds: float | None
    eligible_clips: int
    speakers: list[TrainingSpeaker]
    status: str
    trained_jobs: list[str]


class TrainingPrepare(BaseModel):
    project_id: int = Field(gt=0)
    source_ids: list[int] = Field(min_length=1, max_length=100)
    speaker_id: int | None = Field(default=None, gt=0)
    reference_clip_id: int | None = None
    epochs: int = Field(default=1, ge=1, le=100)
    batch_size: int = Field(default=4, ge=1, le=16)
    checkpoint_every: int = Field(default=100, ge=1, le=10000)
    sample_texts: list[str] = Field(min_length=3, max_length=3)


class TrainingSample(BaseModel):
    index: int
    label: str
    text: str
    duration_seconds: float
    checkpoint_id: str | None = None


class TrainingReference(BaseModel):
    speaker_name: str
    reference_clip_id: int
    reference_text: str


class TrainingJobOut(BaseModel):
    id: str
    project_id: int
    kind: str
    status: str
    recording_names: list[str]
    speaker_name: str
    speakers: list[TrainingSpeaker] = Field(default_factory=list)
    clip_count: int
    audio_seconds: float
    epochs: int
    environment: str
    step: str
    completed: float | None = None
    total: float | None = None
    updates: int = 0
    gpu_type: str | None = None
    started_at: str | None = None
    ended_at: str | None = None
    error: str | None = None
    output_uri: str | None = None
    can_resume: bool = False
    reference_clip_id: int | None = None
    reference_text: str | None = None
    speaker_references: list[TrainingReference] = Field(default_factory=list)
    samples: list[TrainingSample]
    created_at: datetime


class CheckpointOut(BaseModel):
    counter_label: str = "optimizer update"
    id: str
    job_id: str
    update: int
    speaker_name: str
    speakers: list[TrainingSpeaker] = Field(default_factory=list)
    recording_names: list[str]
    source_ids: list[int]
    clip_count: int
    audio_seconds: float
    base_model: str
    adapter_uri: str
    optimizer_available: bool
    verified: bool
    created_at: datetime


class EvaluationCreate(BaseModel):
    speaker_id: int | None = Field(default=None, gt=0)
    checkpoint_ids: list[str] = Field(min_length=1, max_length=8)
    environment: Literal["cloud", "local"]
    texts: list[str] = Field(min_length=1, max_length=3)


class TrainingCapabilities(BaseModel):
    local_available: bool
    local_reason: str | None
    cloud_available: bool
    cloud_reason: str | None


@router.get("/recordings", response_model=list[TrainingRecording])
def recordings(s: SessionDep, project_id: int, tenant: str | None = None) -> list[TrainingRecording]:
    """List recordings with eligible speakers and completed training history."""
    return [TrainingRecording.model_validate(v) for v in svc.catalog(s, auth.tenant(s, tenant), project_id)]


@router.get("/capabilities", response_model=TrainingCapabilities)
def capabilities() -> TrainingCapabilities:
    """Report whether configured local and cloud execution are available."""
    return TrainingCapabilities.model_validate(svc.capabilities())


@router.get("/jobs", response_model=list[TrainingJobOut])
def jobs(s: SessionDep, project_id: int, tenant: str | None = None) -> list[TrainingJobOut]:
    """List tenant-scoped training and evaluation jobs."""
    return [
        TrainingJobOut.model_validate(svc.job_out(j))
        for j in svc.list_jobs(s, auth.tenant(s, tenant), project_id)
    ]


@router.post("/jobs", response_model=TrainingJobOut, status_code=201)
def prepare(
    body: TrainingPrepare, s: SessionDep, x_user: UserHandle = None, tenant: str | None = None
) -> TrainingJobOut:
    """Freeze selected clips and queue preparation without paid allocation."""
    org = auth.tenant(s, tenant)
    require_writer(auth.user(s, org, x_user))
    return TrainingJobOut.model_validate(svc.job_out(svc.prepare(s, org, body.model_dump())))


@router.post("/jobs/{job_id}/{action}", response_model=TrainingJobOut)
def action(
    job_id: str,
    action: Literal["start", "cancel", "resume"],
    s: SessionDep,
    x_user: UserHandle = None,
    tenant: str | None = None,
) -> TrainingJobOut:
    """Explicitly launch, cancel or prepare recovery of an owned job."""
    org = auth.tenant(s, tenant)
    actor = auth.user(s, org, x_user)
    owner_or_admin(actor) if action == "start" else require_writer(actor)
    return TrainingJobOut.model_validate(svc.job_out(svc.action(s, org, job_id, action)))


@router.get("/checkpoints", response_model=list[CheckpointOut])
def checkpoints(s: SessionDep, project_id: int, tenant: str | None = None) -> list[CheckpointOut]:
    """List checkpoint contents, originating recordings and verification state."""
    return [CheckpointOut.model_validate(v) for v in svc.checkpoints(s, auth.tenant(s, tenant), project_id)]


@router.post("/evaluations", response_model=TrainingJobOut, status_code=201)
def evaluate(
    body: EvaluationCreate, s: SessionDep, x_user: UserHandle = None, tenant: str | None = None
) -> TrainingJobOut:
    """Start an explicitly requested local or paid cloud checkpoint comparison."""
    org = auth.tenant(s, tenant)
    actor = auth.user(s, org, x_user)
    owner_or_admin(actor) if body.environment == "cloud" else require_writer(actor)
    return TrainingJobOut.model_validate(
        svc.job_out(svc.evaluate(s, org, body.checkpoint_ids, body.environment, body.texts, body.speaker_id))
    )


@router.get("/jobs/{job_id}/samples/{index}", response_model=None)
def sample(
    job_id: str, index: int, s: SessionDep, tenant: str | None = None
) -> RedirectResponse | FileResponse:
    """Serve only a listed sample owned by the requesting tenant."""
    path = svc.sample_path(s, auth.tenant(s, tenant), job_id, index)
    if path.startswith("https://"):
        return RedirectResponse(path, status_code=307)
    return FileResponse(path, media_type="audio/wav")
