"""Response and request bodies. ORM objects never leave the API; these do."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ..dataset.contract import DeliveryLabel, Intensity, Record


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


class SourceProgress(BaseModel):
    """How far a recording has got: its latest job, and what it has produced so far."""

    state: Literal["new", "queued", "running", "done", "failed"] = Field(
        description="new: never processed; else the state of its latest scan, build or split"
    )
    job: Literal["analyse", "find", "build", "split"] | None = None
    pct: int | None = None
    step: str | None = None
    error: str | None = None
    finished_at: datetime | None = None
    moments: int = Field(0, description="candidate moments found")
    unanswered: int = Field(0, description="moments still waiting for a Yes or No")
    clips: int = Field(0, description="current clips cut from it")
    analysed: bool = Field(False, description="who speaks when and the sound scores are saved")
    done: list[Literal["analyse", "find", "build", "split"]] = Field(
        default_factory=list, description="jobs that have finished on it at least once"
    )


class SourceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    seq: int
    file_name: str
    youtube_video_id: str | None = None
    upload_speaker_id: int | None = None
    upload_speaker_ids: list[int] = Field(default_factory=list)
    duration_s: float | None
    sample_rate: int | None
    channels: int | None
    licence_note: str
    num_speakers: int | None
    added_at: datetime
    rights_status: Literal["pending", "approved", "rejected"]
    rights_evidence_ref: str | None
    progress: SourceProgress | None = Field(None, description="in the library list only")


class YouTubeImport(BaseModel):
    url: str = Field(min_length=11, max_length=2048)
    permission: bool = False
    evidence_ref: str = Field(min_length=1, max_length=300)


class ErrorOut(BaseModel):
    detail: str


# ---------------------------------------------------------------- review


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    handle: str | None
    role: str


class SpeakerOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    key: str
    name: str | None


class ClipSummary(BaseModel):
    id: int
    display_number: str
    source_file: str
    start_s: float
    end_s: float
    duration_s: float
    review_status: str
    training_eligible: bool
    suggestions: int
    reviewed_spans: int
    draft_text: str
    proposed_speaker: SpeakerOut | None
    speaker_confirmed: bool
    source_id: int
    verbatim_text: str | None = Field(description="the reviewed transcript, once a person saved one")


class ClipPage(BaseModel):
    total: int
    items: list[ClipSummary]


class RevisionOut(BaseModel):
    revision: int
    note: str | None
    changed_by: str | None
    created_at: datetime


class ClipDetail(BaseModel):
    """One clip: its contract record plus what the review page needs around it."""

    id: int
    record: Record
    proposed_speaker: SpeakerOut | None
    speakers: list[SpeakerOut]
    eligibility_problems: list[str]
    revisions: list[RevisionOut]
    prev_id: int | None
    next_id: int | None


class Edit(BaseModel):
    """Every change names the revision the client saw; a stale one is refused (409)."""

    revision: int = Field(ge=1)


class SpanIn(BaseModel):
    label: DeliveryLabel
    start_s: float = Field(ge=0)
    end_s: float
    intensity: Intensity | None = None
    notes: str | None = None


class SpansEdit(Edit):
    spans: list[SpanIn]


class TranscriptEdit(Edit):
    verbatim: str = Field(min_length=1)
    languages: list[Literal["hi", "en"]] | None = None


class SpeakerEdit(Edit):
    speaker_id: int


class QualityEdit(Edit):
    """Only the checks present in the body change; null means "not checked"."""

    intelligible: bool | None = None
    complete_words: bool | None = None
    single_speaker: bool | None = None
    own_laugh: bool | None = None
    no_background_or_music: bool | None = None
    no_audible_artifacts: bool | None = None
    transcript_correct: bool | None = None
    channel_mix_reviewed: bool | None = None


class RightsEdit(Edit):
    status: Literal["pending", "approved", "rejected"]
    evidence_ref: str | None = None
    permitted_scope: str | None = None
    expiry: date | None = None


class ApproveEdit(Edit):
    """'Approve as heard': the first listener's whole review in one step."""

    spans: list[SpanIn] = Field(min_length=1)
    verbatim: str = Field(min_length=1)
    languages: list[Literal["hi", "en"]] = Field(min_length=1)
    speaker_id: int
    split: Literal["train", "validation", "test"]
    quality: dict[str, bool]


class RecordingRightsEdit(RightsEdit):
    """Rights for every clip of the edited clip's recording."""


class RightsResult(BaseModel):
    clip: ClipDetail
    clips_changed: int


class ReviewEdit(Edit):
    status: Literal["draft", "needs_correction", "approved", "rejected"]
    reasons: list[str] = Field(default_factory=list)
    split: Literal["unassigned", "train", "validation", "test"] | None = None
    second: bool = False


class MomentClip(BaseModel):
    id: int
    display_number: str
    review_status: str


class MomentOut(BaseModel):
    """A candidate moment: where it is, how strongly the detector heard it, and the answer."""

    id: int
    at_s: float = Field(description="the peak, in seconds from the start of the recording")
    start_s: float
    end_s: float
    score: float
    below_threshold: bool
    origin: Literal["auto", "marked", "manual"]
    decision: Literal["pending", "accepted", "rejected", "needs_review"]
    decided_by: Literal["auto", "human"] | None = Field(description="auto: accepted by its detector score")
    reviewer: str | None
    music: float | None
    crowd: float | None
    clips: list[MomentClip]
    voice: int | None = Field(
        None, description="suggested: which voice laughs (1 talks most), from the analysis; not reviewed"
    )
    voice_confidence: float | None = None
    voice_ambiguous: bool = Field(False, description="two voices are about as likely")


class RunStage(BaseModel):
    """One step of a job, in the order the job takes them."""

    key: str
    label: str
    started_at: datetime | None = None
    ended_at: datetime | None = None
    skipped: bool = Field(False, description="not needed this time (a later step started first)")


class RunLogLine(BaseModel):
    """One timestamped line of what a job did."""

    at: datetime
    text: str


class RunOut(BaseModel):
    id: int
    source_id: int | None = None
    kind: Literal["analyse", "find", "build", "split", "export", "import"]
    status: Literal["queued", "running", "done", "failed"]
    step: str | None
    pct: int | None
    error: str | None
    started_at: datetime
    finished_at: datetime | None
    found: int | None = Field(None, description="scan: candidates found")
    added: int | None = Field(None, description="scan: new candidates; split: new clips")
    stages: list[RunStage] = Field(default_factory=list, description="every step, with its times")
    log: list[RunLogLine] = Field(
        default_factory=list, description="what the job did, a timestamped line per step"
    )
    ahead: int | None = Field(None, description="queued: jobs waiting before this one")
    where: Literal["here", "gpu", "cpu"] = Field(
        "here",
        description="here: this Mac's workers; gpu: rented machines (GPU, and CPU for a split); "
        "cpu: a rented CPU machine does all of it",
    )


class SourceRuns(BaseModel):
    """A recording's jobs, newest first."""

    source_id: int
    file_name: str
    runs: list[RunOut]


class ProcessRequest(BaseModel):
    source_ids: list[int] = Field(min_length=1, max_length=100)
    job: Literal["analyse", "find", "split"]
    where: Literal["here", "gpu", "cpu"] = Field(
        "here",
        description="gpu: on rented machines (analyse or split; costs money, owners and admins); "
        "cpu: the same on a rented CPU machine only (slower)",
    )


class ProcessResult(BaseModel):
    source_id: int
    run: RunOut | None = None
    error: str | None = Field(None, description="why this recording was not queued")


class MomentsPage(BaseModel):
    source: SourceOut
    category: str
    threshold: float
    moments: list[MomentOut]
    to_build: int = Field(description="yes answers without a clip yet")
    runs: list[RunOut] = Field(description="the last job of each kind, newest first")
    analysed: bool = Field(False, description="who speaks when and the sound scores are saved")
    voices: int | None = Field(None, description="voices the analysis found")


class DecisionEdit(BaseModel):
    decision: Literal["pending", "accepted", "rejected"]


class UploadCheck(BaseModel):
    sha256: str = Field(pattern=r"^[0-9a-fA-F]{64}$", description="SHA-256 of the file's bytes")


class UploadCheckResult(BaseModel):
    source: SourceOut | None = Field(description="the recording with exactly these bytes, if any")


class UploadResult(BaseModel):
    source: SourceOut
    created: bool = Field(description="false: the same audio was already in the library")
    scan: RunOut | None = Field(description="the scan queued for it, if one was")


class ExportOut(BaseModel):
    id: int
    name: str
    created_at: datetime
    scope: str
    clip_count: int
    minutes: float
    schema_version: str | None
    source_id: int | None = Field(default=None, description="only this recording's clips")
    speaker_id: int | None = Field(default=None, description="only this speaker's clips")
    gcs_folder: str | None = Field(
        default=None,
        description="the package unpacked in the bucket (gs://.../): give this to a training job",
    )
    gcs_zip: str | None = Field(default=None, description="the package's ZIP in the bucket (gs://...)")
    console_url: str | None = Field(default=None, description="the package in the Google Cloud console")


class ExportsPage(BaseModel):
    exports: list[ExportOut]
    counts: dict[str, int] = Field(description="clips each scope would export now")
    blocking: dict[str, int] = Field(
        description="why approved clips are not training-ready: open gate -> clips it holds back"
    )


class ExportCreate(BaseModel):
    scope: Literal["eligible", "approved", "all"] = "eligible"
    source_id: int | None = Field(default=None, description="only this recording's clips")
    speaker_id: int | None = Field(default=None, description="only this speaker's clips")


class SourceRightsEdit(BaseModel):
    """Permission to use a recording, for all its clips (now and built later)."""

    status: Literal["pending", "approved", "rejected"]
    evidence_ref: str | None = None
    permitted_scope: str | None = None
    expiry: date | None = None


class SourceSpeakersEdit(BaseModel):
    speaker_ids: list[int] = Field(default_factory=list, max_length=100)
    speaker_names: list[str] = Field(default_factory=list, max_length=100)


class SourceRightsResult(BaseModel):
    source: SourceOut
    clips_changed: int


class SpeakerSummary(BaseModel):
    """A speaker with what their clips amount to."""

    id: int
    key: str
    name: str | None
    clips: int
    confirmed: int = Field(description="clips whose speaker a person confirmed")
    approved: int
    eligible: int = Field(description="training-ready clips")
    laughing: int
    seconds: float = Field(description="audio in approved clips")
    recordings: list[str]
    sample_clip_id: int | None = Field(description="a clip to hear the voice in")


class SpeakerCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)


class SpeakerRename(BaseModel):
    name: str | None = Field(default=None, max_length=200, description="blank clears the name")


class SpeakerMerge(BaseModel):
    into_id: int = Field(description="the speaker this voice really is")


class MergeResult(BaseModel):
    into: SpeakerOut
    clips_moved: int


class ProjectSettings(BaseModel):
    project: str
    require_second_listener: bool = Field(
        description="expressive clips need a second, different listener before they are training-ready"
    )
    auto_approve: bool = Field(
        description='built clips are approved by the machine (reviewer "auto") without anyone listening'
    )
    spot_checks: dict[str, int] = Field(
        default_factory=dict,
        description="machine-approved clips picked for a person: waiting, confirmed, rejected",
    )


class ProjectSettingsEdit(BaseModel):
    """Only the fields given change."""

    require_second_listener: bool | None = None
    auto_approve: bool | None = None


class ProjectSettingsResult(ProjectSettings):
    clips_changed: int = Field(description="clips whose training-ready state changed")
    clips_approved: int = Field(default=0, description="drafts the machine approved just now")
    clips_left: dict[str, int] = Field(
        default_factory=dict, description="drafts left for a person, by reason"
    )


class EmotionCount(BaseModel):
    clips: int
    seconds: float


class DashboardRecording(BaseModel):
    id: int
    seq: int
    file_name: str
    hours: float
    clips: int
    approved: int
    rejected: int
    eligible: int
    clip_hours: float
    emotion: dict[str, EmotionCount] = Field(description="per emotional delivery label")


class DashboardSpeaker(BaseModel):
    id: int
    name: str
    clips: int
    approved: int
    emotion: dict[str, EmotionCount]


class DashboardReviewer(BaseModel):
    handle: str
    name: str
    machine: bool = Field(description="the automatic reviewer")
    approved: int = Field(description="clips whose approval is theirs")
    labels: int = Field(description="delivery spans they set")
    changes: int = Field(description="clip revisions they made")
    last_active: datetime | None


class DashboardDay(BaseModel):
    day: str
    people: int
    machine: int


class DashboardRun(BaseModel):
    id: int
    kind: str
    status: str
    recording: str | None
    source_id: int | None
    started_at: datetime
    minutes: float | None
    error: str | None


class Dashboard(BaseModel):
    recordings: list[DashboardRecording]
    speakers: list[DashboardSpeaker]
    reviewers: list[DashboardReviewer]
    activity: list[DashboardDay] = Field(description="clip changes per day, the last two weeks")
    runs: list[DashboardRun] = Field(description="the latest jobs")
    spot_checks: dict[str, int]
    emotion: dict[str, EmotionCount] = Field(description="the whole project, per emotional label")


# --- audio map (services/audio_map.py) -------------------------------------------------------------


class AudioLevels(BaseModel):
    """Per bin: the peak sample, loudness and noise floor (dBFS), the share of silence, and how many
    samples sit at full scale (clipping, likely)."""

    peak: list[float]
    rms: list[float]
    loudness_db: list[float]
    noise_db: list[float]
    silence: list[float]
    clipped: list[int]
    spectrum: AudioSpectrum


class AudioSpectrum(BaseModel):
    """How loud each pitch band is per bin: one byte (0..255 across db_range) per band, bin after
    bin, base64. Bands are log-spaced; bands_hz gives each one's lowest frequency."""

    bands_hz: list[int]
    db_range: list[float]
    data: str


class AudioSoundTrack(BaseModel):
    """The sound model's score for one kind of sound (0..1), the highest per bin."""

    key: str
    label: str
    colour: str
    threshold: float
    values: list[float]


class AudioTurn(BaseModel):
    start_s: float
    end_s: float
    label: str


class AudioSpan(BaseModel):
    start_s: float
    end_s: float


class AudioVoice(BaseModel):
    """A voice of the analysis, named after the speaker of its clips when there are any."""

    label: str
    name: str
    speaker_id: int | None
    colour: str


class AudioSummary(BaseModel):
    """Shares of the time (0..1) and levels (dBFS) of the recording, or of the window shown."""

    speech: float
    overlap: float
    silence: float
    laugh: float
    music: float
    crowd: float
    noise_floor_db: float | None
    speech_db: float | None
    snr_db: float | None
    clipped_s: float
    voice_seconds: dict[str, float]


class AudioMap(BaseModel):
    source_id: int
    duration_s: float
    start_s: float
    end_s: float
    bin_s: float
    levels: AudioLevels
    sounds: list[AudioSoundTrack]
    turns: list[AudioTurn]
    overlaps: list[AudioSpan]
    voices: list[AudioVoice]
    summary: AudioSummary
