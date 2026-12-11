"""Versioned, secret-free contracts shared by the coordinator and disposable pods."""

from __future__ import annotations

import hashlib
from typing import Any, Literal
from urllib.parse import unquote, urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    model_serializer,
    model_validator,
)


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


def canonical_gcs_uri(value: str, bucket: str) -> str:
    """Accept an object reference, preserving literal # characters in gs:// names."""
    value = value.strip().strip("\"'")
    if value.startswith("gs://"):
        host, separator, name = value[5:].partition("/")
    else:
        parsed = urlsplit(value)
        if parsed.scheme != "https" or parsed.query or parsed.fragment:
            raise ValueError("Use a gs:// reference or an unsigned, URL-encoded GCS object URL")
        if parsed.netloc == "storage.googleapis.com":
            host, separator, name = parsed.path.lstrip("/").partition("/")
        elif parsed.netloc == f"{bucket}.storage.googleapis.com":
            host, separator, name = bucket, "/", parsed.path.lstrip("/")
        else:
            raise ValueError("Only Google Cloud Storage object URLs are accepted")
        name = unquote(name)
    if host != bucket or not separator or not name or any(ord(c) < 32 for c in name):
        raise ValueError("Object must be in the configured bucket")
    return f"gs://{bucket}/{name}"


class ObjectRef(Contract):
    uri: str
    generation: int = Field(gt=0)
    size_bytes: int = Field(ge=0)


class Artifact(ObjectRef):
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class AnalysisOptions(Contract):
    num_speakers: int = Field(default=2, ge=1, le=20)
    diarization_model: str
    vosk_model: str
    min_clip_ms: int = Field(default=1000, ge=100)
    max_clip_ms: int = Field(default=30000, ge=1000, le=120000)
    boundary_guard_ms: int = Field(default=100, ge=0, le=1000)
    cpu_workers: int = Field(default=4, ge=1, le=32)
    categories_sha256: str
    # where the analysis (who speaks when, the sound scores) runs: a GPU, or a CPU machine's cores
    device: Literal["cuda", "cpu"] = "cuda"

    @model_serializer(mode="wrap")
    def _written(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        # the GPU (the usual) goes unsaid: a spec workers from before "device" existed still read
        data: dict[str, Any] = handler(self)
        if data.get("device") == "cuda":
            data.pop("device")
        return data

    @model_validator(mode="after")
    def lengths(self) -> AnalysisOptions:
        if self.min_clip_ms > self.max_clip_ms:
            raise ValueError("Minimum clip length exceeds maximum")
        return self


class RecordingSpec(Contract):
    schema_version: Literal[1] = 1
    job_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    tenant_id: int
    project_id: int
    source: ObjectRef
    output_uri: str
    authorized_media: Literal[True]
    options: AnalysisOptions

    analysis_result_uri: str = ""


class JobSpec(RecordingSpec):
    recordings: list[RecordingSpec] = Field(default_factory=list, max_length=50)

    @model_validator(mode="after")
    def batch_scope(self) -> JobSpec:
        identities = [recording.job_id for recording in self.recordings]
        if len(identities) != len(set(identities)) or self.job_id in identities:
            raise ValueError("Batch recording IDs must be distinct")
        parent = self.output_uri.rsplit("/", 1)[0] + "/"
        for recording in self.recordings:
            if (
                recording.tenant_id != self.tenant_id
                or recording.project_id != self.project_id
                or not recording.output_uri.startswith(parent)
            ):
                raise ValueError("Batch recordings must stay within their tenant and project")
        return self


class Interval(Contract):
    start_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0)
    speaker: str | None = None
    kind: str = "speech"
    overlap: bool = False
    score: float | None = None

    @model_validator(mode="after")
    def bounds(self) -> Interval:
        if self.end_ms <= self.start_ms:
            raise ValueError("Empty or reversed interval")
        return self


class Analysis(Contract):
    schema_version: Literal[1] = 1
    job_id: str
    source: ObjectRef
    source_sha256: str
    duration_ms: int = Field(gt=0)
    turns: list[Interval]
    single_speaker: list[Interval]
    events: list[Interval]
    versions: dict[str, str]


class StageResult(Contract):
    schema_version: Literal[1] = 1
    job_id: str
    stage: Literal["gpu", "cpu"]
    artifacts: list[Artifact]
    elapsed_seconds: float = Field(ge=0)


def clip_id(source_sha256: str, start_ms: int, end_ms: int) -> str:
    """Stable clip identity across pod retries, using immutable media and original offsets."""
    return hashlib.sha256(f"{source_sha256}:{start_ms}:{end_ms}".encode()).hexdigest()
