"""Response and request bodies. ORM objects never leave the API; these do."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict


class Health(BaseModel):
    status: str
    database: bool
    version: str


class SpeakerMinutes(BaseModel):
    clips: int
    minutes: float


class EmotionSummary(BaseModel):
    clips: int
    minutes: float
    speakers: dict[str, SpeakerMinutes]


class DatasetStats(BaseModel):
    sources: int
    source_minutes: float
    sources_without_duration: int
    clips: int
    clip_minutes: float
    by_emotion: dict[str, EmotionSummary]
    moments: dict[str, dict[str, int]]


class SourceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    file_name: str
    duration_s: float | None
    sample_rate: int | None
    licence_note: str
    num_speakers: int | None
    added_at: datetime


class ErrorOut(BaseModel):
    detail: str
