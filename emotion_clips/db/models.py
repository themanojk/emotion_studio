"""Database schema: one row per source recording, speaker, detected moment, clip, run and export.

Audio stays on disk (data/); the database records what exists, what was decided and why,
so the dataset can be counted, reviewed and reproduced. Postgres (docker compose up -d db);
EMOTION_CLIPS_DB overrides the URL (tests use SQLite).
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (JSON, Boolean, CheckConstraint, DateTime, Float, ForeignKey, Index, Integer, String, Text,
                        UniqueConstraint)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


JSONType = JSON().with_variant(JSONB(), "postgresql")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


# moment decisions
PENDING, ACCEPTED, REJECTED, NEEDS_REVIEW = "pending", "accepted", "rejected", "needs_review"
DECISIONS = (PENDING, ACCEPTED, REJECTED, NEEDS_REVIEW)
# clip status
KEPT, DROPPED = "kept", "dropped"


class Project(Base):
    """Groups recordings from one source so speakers and settings carry across them (FR-3)."""
    __tablename__ = "projects"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), unique=True)
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    sources: Mapped[list[Source]] = relationship(back_populates="project")


class Source(Base):
    """One audio recording. Identified by content hash, so the same file is never added twice."""
    __tablename__ = "sources"
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"))
    sha256: Mapped[str] = mapped_column(String(64), unique=True)
    path: Mapped[str] = mapped_column(Text)                    # where the original lives now
    file_name: Mapped[str] = mapped_column(String(500))
    duration_s: Mapped[float | None] = mapped_column(Float)
    sample_rate: Mapped[int | None] = mapped_column(Integer)
    loudness_dbfs: Mapped[float | None] = mapped_column(Float)
    size_bytes: Mapped[int | None] = mapped_column(Integer)
    licence_note: Mapped[str] = mapped_column(String(200), default="own recording")
    num_speakers: Mapped[int | None] = mapped_column(Integer)  # if known (1 = skip diarization)
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    project: Mapped[Project] = relationship(back_populates="sources")
    moments: Mapped[list[Moment]] = relationship(back_populates="source")
    clips: Mapped[list[Clip]] = relationship(back_populates="source")


class Speaker(Base):
    """A voice, consistent across files of a project. Fingerprints live in data/speakers/."""
    __tablename__ = "speakers"
    __table_args__ = (UniqueConstraint("project_id", "key"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"))
    key: Mapped[str] = mapped_column(String(100))              # spk_001
    name: Mapped[str | None] = mapped_column(String(200))      # "Anita"
    merged_into_id: Mapped[int | None] = mapped_column(ForeignKey("speakers.id"))  # FR-27
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Category(Base):
    """Mirror of categories.yaml, so every moment and clip points at a known emotion."""
    __tablename__ = "categories"
    name: Mapped[str] = mapped_column(String(50), primary_key=True)
    label: Mapped[str] = mapped_column(String(100))
    family: Mapped[str] = mapped_column(String(10))
    detector: Mapped[str] = mapped_column(String(20))
    classes: Mapped[list] = mapped_column(JSONType)
    tag: Mapped[str | None] = mapped_column(String(50))
    threshold: Mapped[float] = mapped_column(Float)
    min_length: Mapped[float] = mapped_column(Float)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Run(Base):
    """One find / build / export, with everything needed to reproduce it."""
    __tablename__ = "runs"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(20))              # find | build | export | import
    source_id: Mapped[int | None] = mapped_column(ForeignKey("sources.id"))
    status: Mapped[str] = mapped_column(String(20), default="running")   # running | done | failed
    params: Mapped[dict] = mapped_column(JSONType, default=dict)   # thresholds, options
    versions: Mapped[dict] = mapped_column(JSONType, default=dict) # app + model versions, category config hash
    error: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Moment(Base):
    """A candidate emotional moment in a source, and what was decided about it."""
    __tablename__ = "moments"
    __table_args__ = (
        UniqueConstraint("source_id", "category", "start_ms"),
        CheckConstraint(f"decision IN {DECISIONS}", name="ck_moment_decision"),
        Index("ix_moments_queue", "decision", "category"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id"))
    category: Mapped[str] = mapped_column(ForeignKey("categories.name"))
    run_id: Mapped[int | None] = mapped_column(ForeignKey("runs.id"))
    start_ms: Mapped[int] = mapped_column(Integer)
    end_ms: Mapped[int] = mapped_column(Integer)
    peak_ms: Mapped[int | None] = mapped_column(Integer)
    score: Mapped[float] = mapped_column(Float)                # raw detector score
    confidence: Mapped[float | None] = mapped_column(Float)    # calibrated, once routing exists
    origin: Mapped[str] = mapped_column(String(20), default="auto")   # auto | marked | manual
    decision: Mapped[str] = mapped_column(String(20), default=PENDING)
    decision_reason: Mapped[str | None] = mapped_column(Text)
    decided_by: Mapped[str | None] = mapped_column(String(20)) # auto | human
    reviewer: Mapped[str | None] = mapped_column(String(100))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    spot_check: Mapped[bool] = mapped_column(Boolean, default=False)
    speaker_id: Mapped[int | None] = mapped_column(ForeignKey("speakers.id"))
    owner_confidence: Mapped[float | None] = mapped_column(Float)
    owner_ambiguous: Mapped[bool] = mapped_column(Boolean, default=False)
    music: Mapped[float | None] = mapped_column(Float)
    crowd: Mapped[float | None] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    source: Mapped[Source] = relationship(back_populates="moments")
    speaker: Mapped[Speaker | None] = relationship()


class Clip(Base):
    """A cut, transcribed, tagged training clip."""
    __tablename__ = "clips"
    __table_args__ = (
        CheckConstraint(f"status IN {(KEPT, DROPPED)}", name="ck_clip_status"),
        Index("ix_clips_dataset", "status", "emotion", "speaker_id"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    clip_key: Mapped[str] = mapped_column(String(200), unique=True)   # learn_00-12-31
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id"))
    run_id: Mapped[int | None] = mapped_column(ForeignKey("runs.id"))
    speaker_id: Mapped[int | None] = mapped_column(ForeignKey("speakers.id"))
    emotion: Mapped[str] = mapped_column(ForeignKey("categories.name"))   # clip label ("neutral" for contrast)
    emotion_score: Mapped[float | None] = mapped_column(Float)
    start_s: Mapped[float] = mapped_column(Float)
    end_s: Mapped[float] = mapped_column(Float)
    duration_s: Mapped[float] = mapped_column(Float)
    audio_path: Mapped[str] = mapped_column(Text)              # relative to the data folder
    transcript: Mapped[str] = mapped_column(Text, default="")
    tagged_text: Mapped[str] = mapped_column(Text, default="")
    tagged_detailed: Mapped[str | None] = mapped_column(Text)
    events: Mapped[list] = mapped_column(JSONType, default=list)   # [{"type":"laugh","start":3.1,"end":3.9}]
    words: Mapped[list] = mapped_column(JSONType, default=list)
    asr_conf: Mapped[float | None] = mapped_column(Float)
    other_speech: Mapped[float | None] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(10), default=KEPT)
    drop_reason: Mapped[str | None] = mapped_column(Text)
    edited: Mapped[bool] = mapped_column(Boolean, default=False)
    reviewed_by: Mapped[str | None] = mapped_column(String(100))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    source: Mapped[Source] = relationship(back_populates="clips")
    speaker: Mapped[Speaker | None] = relationship()
    moments: Mapped[list[Moment]] = relationship(secondary="clip_moments")


class ClipMoment(Base):
    __tablename__ = "clip_moments"
    clip_id: Mapped[int] = mapped_column(ForeignKey("clips.id", ondelete="CASCADE"), primary_key=True)
    moment_id: Mapped[int] = mapped_column(ForeignKey("moments.id", ondelete="CASCADE"), primary_key=True)


class Export(Base):
    __tablename__ = "exports"
    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("runs.id"))
    path: Mapped[str] = mapped_column(Text)
    clip_count: Mapped[int] = mapped_column(Integer)
    minutes: Mapped[float] = mapped_column(Float)
    summary: Mapped[dict] = mapped_column(JSONType, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
