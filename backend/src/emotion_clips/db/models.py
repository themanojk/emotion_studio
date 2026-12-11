"""Database schema: one row per source recording, speaker, detected moment, clip, run and export.

Audio stays on disk (data/); the database records what exists, what was decided and why,
so the dataset can be counted, reviewed and reproduced. Postgres (docker compose up -d db);
EMOTION_CLIPS_DB overrides the URL (tests use SQLite).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy import false as sa_false
from sqlalchemy import true as sa_true
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

JSONType = JSON().with_variant(JSONB(), "postgresql")


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


# moment decisions (machine detections and what happened to them)
PENDING, ACCEPTED, REJECTED, NEEDS_REVIEW = "pending", "accepted", "rejected", "needs_review"
DECISIONS = (PENDING, ACCEPTED, REJECTED, NEEDS_REVIEW)

# dataset contract vocabularies (config/dataset/field-contract.json, collection-rules.txt)
DELIVERY_LABELS = ("neutral", "speaker_smiling", "speaker_laughing_words", "standalone_laughter")
INTENSITIES = ("subtle", "moderate", "strong")
REVIEW_STATUSES = ("draft", "needs_correction", "approved", "rejected")
DRAFT, NEEDS_CORRECTION, APPROVED = "draft", "needs_correction", "approved"
RIGHTS_STATUSES = ("pending", "approved", "rejected")
SPLITS = ("unassigned", "train", "validation", "test")
SPEAKER_STATUSES = ("unreviewed", "confirmed")
TRANSCRIPT_STATUSES = ("automatic_unreviewed", "corrected", "verified")
QUALITY_CHECKS = (
    "intelligible",
    "complete_words",
    "single_speaker",
    "own_laugh",
    "no_background_or_music",
    "no_audible_artifacts",
    "transcript_correct",
    "channel_mix_reviewed",
)


# user roles
OWNER, ADMIN, ANNOTATOR, VIEWER = "owner", "admin", "annotator", "viewer"
ROLES = (OWNER, ADMIN, ANNOTATOR, VIEWER)


class Tenant(Base):
    """An organisation. Every project, and through it every recording and clip, belongs to one."""

    __tablename__ = "tenants"
    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(String(60), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    users: Mapped[list[User]] = relationship(back_populates="tenant")
    projects: Mapped[list[Project]] = relationship(back_populates="tenant")


class User(Base):
    """A person in a tenant. No login yet: the CLI and API act as the tenant's owner until auth exists."""

    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("tenant_id", "email"),
        UniqueConstraint("tenant_id", "handle", name="uq_users_tenant_handle"),
        CheckConstraint(f"role IN {ROLES}", name="ck_user_role"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"))
    email: Mapped[str] = mapped_column(String(320))
    # pseudonymous reviewer ID written into exported records (never the email or name)
    handle: Mapped[str | None] = mapped_column(String(60))
    name: Mapped[str] = mapped_column(String(200))
    role: Mapped[str] = mapped_column(String(20), default=ANNOTATOR)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    password_hash: Mapped[str | None] = mapped_column(String(255))  # set once auth exists
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    tenant: Mapped[Tenant] = relationship(back_populates="users")


class Project(Base):
    """Groups recordings from one source so speakers and settings carry across them (FR-3)."""

    __tablename__ = "projects"
    __table_args__ = (UniqueConstraint("tenant_id", "name"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    notes: Mapped[str | None] = mapped_column(Text)
    # collection rules section 7 asks a second, different listener for expressive clips; a project
    # owner may waive it (the exported rules then say so)
    require_second_listener: Mapped[bool] = mapped_column(Boolean, default=True, server_default=sa_true())
    # built clips are approved by the machine (reviewer "auto") without anyone listening; see dataset/auto.py
    auto_approve: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sa_false())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    tenant: Mapped[Tenant] = relationship(back_populates="projects")
    sources: Mapped[list[Source]] = relationship(back_populates="project")


class RemoteMediaJob(Base):
    """Durable coordinator state; pod credentials never enter this row or GCS manifests."""

    __tablename__ = "remote_media_jobs"
    __table_args__ = (UniqueConstraint("project_id", "request_key", name="uq_remote_job_request"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), index=True)
    request_key: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(30), default="draft", index=True)
    spec: Mapped[dict[str, Any]] = mapped_column(JSONType)
    state: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    progress: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Source(Base):
    """One audio recording. Identified by content hash, so the same file is never added twice to a project."""

    __tablename__ = "sources"
    __table_args__ = (
        UniqueConstraint("project_id", "sha256"),
        UniqueConstraint("project_id", "normalized_sha256", name="uq_sources_normalized"),
        UniqueConstraint("project_id", "youtube_video_id", name="uq_sources_youtube"),
        UniqueConstraint("project_id", "seq", name="uq_sources_project_seq"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"))
    seq: Mapped[int] = mapped_column(Integer)  # 1, 2, 3 within the project: first half of "1-221"
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    normalized_sha256: Mapped[str | None] = mapped_column(String(64))
    normalization_profile: Mapped[str | None] = mapped_column(String(60))
    youtube_video_id: Mapped[str | None] = mapped_column(String(11))
    upload_speakers: Mapped[list[Speaker]] = relationship(secondary="source_speakers")

    @property
    def upload_speaker_ids(self) -> list[int]:
        return [speaker.id for speaker in self.upload_speakers]

    @property
    def upload_speaker_id(self) -> int | None:
        return self.upload_speakers[0].id if len(self.upload_speakers) == 1 else None

    path: Mapped[str | None] = mapped_column(Text)  # where the original lives now (None: not on this machine)
    file_name: Mapped[str] = mapped_column(String(500))
    duration_s: Mapped[float | None] = mapped_column(Float)
    sample_rate: Mapped[int | None] = mapped_column(Integer)
    channels: Mapped[int | None] = mapped_column(Integer)
    codec: Mapped[str | None] = mapped_column(String(40))
    original_capture_lossy: Mapped[bool | None] = mapped_column(Boolean)  # how it was recorded, if known
    acquisition_record_ref: Mapped[str | None] = mapped_column(
        String(300)
    )  # permission record, kept elsewhere
    loudness_dbfs: Mapped[float | None] = mapped_column(Float)
    size_bytes: Mapped[int | None] = mapped_column(Integer)
    licence_note: Mapped[str] = mapped_column(String(200), default="own recording")
    num_speakers: Mapped[int | None] = mapped_column(Integer)  # if known (1 = skip diarization)
    # permission to use the recording, decided once by a person for all its clips (each clip
    # carries a copy in its own rights fields, as the contract record needs)
    rights_status: Mapped[str] = mapped_column(String(20), default="pending", server_default="pending")
    rights_evidence_ref: Mapped[str | None] = mapped_column(String(300))
    rights_scope: Mapped[str | None] = mapped_column(Text)
    rights_expiry: Mapped[str | None] = mapped_column(String(30))  # ISO date
    rights_set_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", name="fk_sources_rights_set_by")
    )
    rights_set_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    project: Mapped[Project] = relationship(back_populates="sources")
    moments: Mapped[list[Moment]] = relationship(back_populates="source")
    clips: Mapped[list[Clip]] = relationship(back_populates="source")


class SourceVideo(Base):
    """Every authorized YouTube origin, including alternate IDs with identical decoded audio."""

    __tablename__ = "source_videos"
    __table_args__ = (UniqueConstraint("project_id", "video_id", name="uq_source_videos_identity"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"))
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id"))
    video_id: Mapped[str] = mapped_column(String(11))
    evidence_ref: Mapped[str] = mapped_column(Text)
    authorized_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Speaker(Base):
    """A voice, consistent across files of a project. Fingerprints live in data/speakers/."""

    __tablename__ = "speakers"
    __table_args__ = (UniqueConstraint("project_id", "key"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"))
    key: Mapped[str] = mapped_column(String(100))  # spk_001
    name: Mapped[str | None] = mapped_column(String(200))  # "Anita"
    merged_into_id: Mapped[int | None] = mapped_column(ForeignKey("speakers.id"))  # FR-27
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SourceSpeaker(Base):
    """Speakers declared by the uploader as participants, not per-clip confirmations."""

    __tablename__ = "source_speakers"
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id"), primary_key=True)
    speaker_id: Mapped[int] = mapped_column(ForeignKey("speakers.id"), primary_key=True)


class Category(Base):
    """Mirror of categories.yaml, so every moment and clip points at a known emotion."""

    __tablename__ = "categories"
    name: Mapped[str] = mapped_column(String(50), primary_key=True)
    label: Mapped[str] = mapped_column(String(100))
    family: Mapped[str] = mapped_column(String(10))
    detector: Mapped[str] = mapped_column(String(20))
    classes: Mapped[list[Any]] = mapped_column(JSONType)
    tag: Mapped[str | None] = mapped_column(String(50))
    threshold: Mapped[float] = mapped_column(Float)
    min_length: Mapped[float] = mapped_column(Float)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Run(Base):
    """One find / build / export, with everything needed to reproduce it."""

    __tablename__ = "runs"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(20))  # find | build | export | import
    source_id: Mapped[int | None] = mapped_column(ForeignKey("sources.id"))
    # queued (waiting for a worker) | running | done | failed
    status: Mapped[str] = mapped_column(String(20), default="running")
    params: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)  # thresholds, options
    versions: Mapped[dict[str, Any]] = mapped_column(
        JSONType, default=dict
    )  # app + model versions, category config hash
    error: Mapped[str | None] = mapped_column(Text)
    # what a running job is doing now, for the UI: {"step": "...", "pct": 0-100}
    progress: Mapped[dict[str, Any] | None] = mapped_column(JSONType)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Moment(Base):
    """A candidate emotional moment in a source, and what was decided about it."""

    __tablename__ = "moments"
    __table_args__ = (
        UniqueConstraint("source_id", "category", "anchor_ms"),
        CheckConstraint(f"decision IN {DECISIONS}", name="ck_moment_decision"),
        Index("ix_moments_queue", "decision", "category"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    snippet_uri: Mapped[str | None] = mapped_column(Text)
    snippet_key: Mapped[str | None] = mapped_column(String(120))
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id"))
    category: Mapped[str] = mapped_column(ForeignKey("categories.name"))
    run_id: Mapped[int | None] = mapped_column(ForeignKey("runs.id"))
    # where the moment was first found or marked; never changes, so re-runs find the same row
    anchor_ms: Mapped[int] = mapped_column(Integer)
    start_ms: Mapped[int] = mapped_column(Integer)
    end_ms: Mapped[int] = mapped_column(Integer)
    peak_ms: Mapped[int | None] = mapped_column(Integer)
    score: Mapped[float] = mapped_column(Float)  # raw detector score
    confidence: Mapped[float | None] = mapped_column(Float)  # calibrated, once routing exists
    origin: Mapped[str] = mapped_column(String(20), default="auto")  # auto | marked | manual
    decision: Mapped[str] = mapped_column(String(20), default=PENDING)
    decision_reason: Mapped[str | None] = mapped_column(Text)
    decided_by: Mapped[str | None] = mapped_column(String(20))  # auto | human
    reviewer: Mapped[str | None] = mapped_column(String(100))
    decided_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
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
    """One dataset record (aayam-expressive-1.0): a speaker-turn excerpt of a source, its audio
    files, draft and reviewed text, delivery labels, quality checks, rights and review state.

    Null means not reviewed yet. Machine output (draft text, word timings, laughter suggestions,
    proposed speaker) never fills a reviewed field. Changing the boundaries makes a new clip
    with parent_id pointing here; every other change bumps `revision` and keeps the old state
    in clip_revisions.
    """

    __tablename__ = "clips"
    __table_args__ = (
        UniqueConstraint("source_id", "uid", name="uq_clips_source_uid"),
        UniqueConstraint("source_id", "seq", name="uq_clips_source_seq"),
        CheckConstraint(f"review_status IN {REVIEW_STATUSES}", name="ck_clip_review_status"),
        CheckConstraint(f"rights_status IN {RIGHTS_STATUSES}", name="ck_clip_rights_status"),
        CheckConstraint(f"split IN {SPLITS}", name="ck_clip_split"),
        CheckConstraint(f"speaker_status IN {SPEAKER_STATUSES}", name="ck_clip_speaker_status"),
        CheckConstraint(f"transcript_status IN {TRANSCRIPT_STATUSES}", name="ck_clip_transcript_status"),
        CheckConstraint("end_s > start_s", name="ck_clip_times"),
        Index("ix_clips_review", "review_status", "training_eligible"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    # contract clip_id: source-<sha12>-speakerturn-<start ms>-<end ms>. Derived from the audio, so the
    # same recording in two projects or tenants gives the same uid: unique per source, not globally
    uid: Mapped[str] = mapped_column(String(120))
    seq: Mapped[int] = mapped_column(Integer)  # second half of the display number "1-221"
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id"))
    run_id: Mapped[int | None] = mapped_column(ForeignKey("runs.id"))
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("clips.id"))
    is_current: Mapped[bool] = mapped_column(Boolean, default=True)  # False once replaced by a child
    revision: Mapped[int] = mapped_column(Integer, default=1)
    # where in the source (absolute seconds)
    start_s: Mapped[float] = mapped_column(Float)
    end_s: Mapped[float] = mapped_column(Float)
    duration_s: Mapped[float] = mapped_column(Float)  # of the derived audio
    # derived training audio (24 kHz mono PCM 16) and the native-format archive extract;
    # paths are relative to the data folder
    wav_path: Mapped[str] = mapped_column(Text)
    wav_sha256: Mapped[str] = mapped_column(String(64))
    wav_sample_rate: Mapped[int] = mapped_column(Integer)
    wav_channels: Mapped[int] = mapped_column(Integer)
    wav_bit_depth: Mapped[int] = mapped_column(Integer)
    archive_path: Mapped[str | None] = mapped_column(Text)
    archive_sha256: Mapped[str | None] = mapped_column(String(64))
    archive_sample_rate: Mapped[int | None] = mapped_column(Integer)
    archive_channels: Mapped[int | None] = mapped_column(Integer)
    archive_subtype: Mapped[str | None] = mapped_column(String(20))
    transformations: Mapped[list[Any]] = mapped_column(JSONType, default=list)
    # speaker: proposed by the pipeline, exported only once a reviewer confirms it
    speaker_id: Mapped[int | None] = mapped_column(ForeignKey("speakers.id"))
    speaker_status: Mapped[str] = mapped_column(String(20), default="unreviewed")
    speaker_reviewer_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    # language and transcript
    language_requested: Mapped[list[Any]] = mapped_column(JSONType, default=lambda: ["hi", "en"])
    language_verified: Mapped[list[Any] | None] = mapped_column(JSONType)
    draft_text: Mapped[str] = mapped_column(Text, default="")
    verbatim_text: Mapped[str | None] = mapped_column(Text)
    model_text: Mapped[str | None] = mapped_column(Text)
    transcript_status: Mapped[str] = mapped_column(String(30), default="automatic_unreviewed")
    normalizer_version: Mapped[str | None] = mapped_column(String(40))
    words: Mapped[list[Any]] = mapped_column(JSONType, default=list)  # relative to clip start
    # delivery: machine proposals only; reviewed labels live in delivery_spans
    machine_suggestions: Mapped[list[Any]] = mapped_column(JSONType, default=list)
    # quality: measured, then human checks (None = not checked)
    peak_dbfs: Mapped[float | None] = mapped_column(Float)
    clipped_sample_fraction: Mapped[float | None] = mapped_column(Float)
    intelligible: Mapped[bool | None] = mapped_column(Boolean)
    complete_words: Mapped[bool | None] = mapped_column(Boolean)
    single_speaker: Mapped[bool | None] = mapped_column(Boolean)
    own_laugh: Mapped[bool | None] = mapped_column(Boolean)
    no_background_or_music: Mapped[bool | None] = mapped_column(Boolean)
    no_audible_artifacts: Mapped[bool | None] = mapped_column(Boolean)
    transcript_correct: Mapped[bool | None] = mapped_column(Boolean)
    channel_mix_reviewed: Mapped[bool | None] = mapped_column(Boolean)
    # rights
    rights_status: Mapped[str] = mapped_column(String(20), default="pending")
    rights_evidence_ref: Mapped[str | None] = mapped_column(String(300))
    rights_scope: Mapped[str | None] = mapped_column(Text)
    rights_expiry: Mapped[str | None] = mapped_column(String(30))  # ISO date
    split: Mapped[str] = mapped_column(String(20), default="unassigned")
    # picked for a person to listen to after the machine approved it (the 10% spot check)
    spot_check: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sa_false())
    # review
    review_status: Mapped[str] = mapped_column(String(20), default=DRAFT)
    reviewer_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    second_reviewer_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rejection_reasons: Mapped[list[Any]] = mapped_column(JSONType, default=list)
    training_eligible: Mapped[bool] = mapped_column(Boolean, default=False)
    # pipeline measurements kept for routing and debugging, not exported
    metrics: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    source: Mapped[Source] = relationship(back_populates="clips")
    speaker: Mapped[Speaker | None] = relationship()
    speaker_reviewer: Mapped[User | None] = relationship(foreign_keys=[speaker_reviewer_id])
    reviewer: Mapped[User | None] = relationship(foreign_keys=[reviewer_id])
    second_reviewer: Mapped[User | None] = relationship(foreign_keys=[second_reviewer_id])
    spans: Mapped[list[DeliverySpan]] = relationship(
        back_populates="clip", cascade="all, delete-orphan", order_by="DeliverySpan.start_s"
    )
    moments: Mapped[list[Moment]] = relationship(secondary="clip_moments")

    @property
    def display_number(self) -> str:
        return f"{self.source.seq}-{self.seq}"


class DeliverySpan(Base):
    """A reviewed delivery label over part of a clip (seconds from clip start). Spans of one
    clip never overlap; what no span covers is unknown, not neutral."""

    __tablename__ = "delivery_spans"
    __table_args__ = (
        CheckConstraint(f"label IN {DELIVERY_LABELS}", name="ck_span_label"),
        CheckConstraint(f"intensity IS NULL OR intensity IN {INTENSITIES}", name="ck_span_intensity"),
        CheckConstraint("start_s >= 0 AND end_s > start_s", name="ck_span_times"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    clip_id: Mapped[int] = mapped_column(ForeignKey("clips.id", ondelete="CASCADE"), index=True)
    label: Mapped[str] = mapped_column(String(40))
    start_s: Mapped[float] = mapped_column(Float)
    end_s: Mapped[float] = mapped_column(Float)
    intensity: Mapped[str | None] = mapped_column(String(10))
    notes: Mapped[str | None] = mapped_column(Text)
    reviewer_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    reviewed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    clip: Mapped[Clip] = relationship(back_populates="spans")
    reviewer: Mapped[User | None] = relationship()


class ClipRevision(Base):
    """The full exported record of a clip as it was before a change, so old revisions survive."""

    __tablename__ = "clip_revisions"
    __table_args__ = (UniqueConstraint("clip_id", "revision", name="uq_clip_revisions_clip_revision"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    clip_id: Mapped[int] = mapped_column(ForeignKey("clips.id", ondelete="CASCADE"))
    revision: Mapped[int] = mapped_column(Integer)
    record: Mapped[dict[str, Any]] = mapped_column(JSONType)
    changed_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ClipMoment(Base):
    __tablename__ = "clip_moments"
    clip_id: Mapped[int] = mapped_column(ForeignKey("clips.id", ondelete="CASCADE"), primary_key=True)
    moment_id: Mapped[int] = mapped_column(ForeignKey("moments.id", ondelete="CASCADE"), primary_key=True)


class Export(Base):
    """A dataset package written to disk (manifest.jsonl + annotations + audio)."""

    __tablename__ = "exports"
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id", name="fk_exports_project_id"))
    schema_version: Mapped[str | None] = mapped_column(String(40))
    manifest_sha256: Mapped[str | None] = mapped_column(String(64))
    run_id: Mapped[int | None] = mapped_column(ForeignKey("runs.id"))
    path: Mapped[str] = mapped_column(Text)
    clip_count: Mapped[int] = mapped_column(Integer)
    minutes: Mapped[float] = mapped_column(Float)
    summary: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class VoiceTrainingJob(Base):
    """Tenant-owned training or checkpoint evaluation with frozen input provenance."""

    __tablename__ = "voice_training_jobs"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), index=True)
    kind: Mapped[str] = mapped_column(String(20), default="training")
    status: Mapped[str] = mapped_column(String(30), default="preparing", index=True)
    spec: Mapped[dict[str, Any]] = mapped_column(JSONType)
    state: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    progress: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class VoiceCheckpoint(Base):
    """Immutable checkpoint catalog entry tied to its training inputs and verification receipt."""

    __tablename__ = "voice_checkpoints"
    __table_args__ = (UniqueConstraint("job_id", "update", name="uq_voice_checkpoint_update"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    job_id: Mapped[str] = mapped_column(ForeignKey("voice_training_jobs.id"), index=True)
    update: Mapped[int] = mapped_column(Integer)
    adapter_uri: Mapped[str] = mapped_column(Text)
    adapter_sha256: Mapped[str] = mapped_column(String(64))
    optimizer_uri: Mapped[str | None] = mapped_column(Text)
    receipt: Mapped[dict[str, Any]] = mapped_column(JSONType)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
