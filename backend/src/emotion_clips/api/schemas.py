"""Response and request bodies. ORM objects never leave the API; these do."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict


class Health(BaseModel):
    status: str
    database: bool
    version: str


class LabelHours(BaseModel):
    reviewed_hours: float
    approved_hours: float


class DatasetStats(BaseModel):
    """Hours as the collection rules count them: unions of intervals, unknown is not neutral."""

    sources: int
    raw_source_hours: float
    sources_without_duration: int
    clips: int
    clips_by_review_status: dict[str, int]
    candidate_hours: float
    approved_hours: float
    unreviewed_hours: float
    training_eligible_clips: int
    training_eligible_hours: float
    labels: dict[str, LabelHours]
    by_speaker: dict[str, dict[str, float]]
    by_language: dict[str, dict[str, float]]
    machine_moments: dict[str, int]


class SourceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    seq: int
    file_name: str
    duration_s: float | None
    sample_rate: int | None
    channels: int | None
    licence_note: str
    num_speakers: int | None
    added_at: datetime


class ErrorOut(BaseModel):
    detail: str
