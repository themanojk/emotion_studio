"""All configuration in one place. Values come from environment variables prefixed
EMOTION_CLIPS_ (or the repo's .env file), with defaults for a local Mac setup."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

# backend/src/emotion_clips/core/settings.py -> repository root
REPO_ROOT = Path(__file__).resolve().parents[4]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="EMOTION_CLIPS_", env_file=REPO_ROOT / ".env", extra="ignore"
    )

    home: Path = REPO_ROOT
    data_dir: Path | None = Field(
        default=None, description="Audio, clips, caches, logs (default <home>/data)"
    )
    db: str = Field(
        default="postgresql+psycopg://emotion:emotion@127.0.0.1:5433/emotion_clips",
        description="SQLAlchemy database URL (docker-compose Postgres by default)",
    )
    redis_url: str = "redis://127.0.0.1:6380/0"
    categories_file: Path | None = Field(default=None, description="Default <home>/config/categories.yaml")
    log_level: str = "INFO"
    log_json: bool = False
    api_host: str = "127.0.0.1"
    api_port: int = 8000
    default_tenant: str = "littra"
    media_storage: str = Field(default="gcs", pattern="^(gcs|local)$")
    gcs_bucket: str = "voice-emotion"
    gcs_prefix: str = Field(default="system_upload", pattern=r"^[A-Za-z0-9][A-Za-z0-9_/-]*$")
    gcs_project: str | None = None
    gcs_signer_email: str | None = None
    signed_url_seconds: int = Field(default=900, ge=60, le=3600)
    media_timeout_seconds: int = Field(default=3600, ge=1)
    upload_max_bytes: int = Field(default=2_000_000_000, ge=1)
    ffmpeg_binary: str = "ffmpeg"
    ffprobe_binary: str = "ffprobe"
    hf_token: str | None = Field(
        default=None, validation_alias=AliasChoices("EMOTION_CLIPS_HF_TOKEN", "HF_TOKEN")
    )
    remote_output_prefix: str = "GPU_POC"
    remote_recording_prefix: str = "audio/"
    runpod_api_key: SecretStr | None = None
    runpod_api_url: str = "https://api.runpod.io/v2"
    runpod_gpu_template: str | None = None
    runpod_cpu_template: str | None = None
    runpod_gpu_type: str = "NVIDIA RTX PRO 4000 Blackwell"
    runpod_gpu_candidates: list[str] = Field(default_factory=list)
    runpod_max_gpu_hourly_usd: float = Field(default=0.69, gt=0)
    runpod_max_cpu_hourly_usd: float = Field(default=0.56, gt=0)
    runpod_cpu_type: str = "cpu5c"
    runpod_cpu_cores: int = Field(default=16, ge=2, le=128)
    runpod_bootstrap: bool = True
    runpod_base_image: str = "python:3.12-slim-bookworm"
    runpod_bundle_uri: str | None = None
    runpod_bundle_sha256: str | None = None
    runpod_gcs_secret_name: str | None = None
    runpod_hf_secret_name: str | None = None
    runpod_min_cuda: str = "13.2"
    runpod_data_centers: list[str] = Field(default_factory=list)
    remote_stage_timeout_seconds: int = Field(default=3600, ge=300, le=86400)
    remote_poll_seconds: int = Field(default=15, ge=5, le=60)
    # Library jobs share one GPU machine and one CPU machine that work through the recordings in
    # turn (services/remote_lanes.py); off: a machine of its own for every recording, one at a time
    remote_shared_machines: bool = True
    remote_lane_idle_seconds: int = Field(default=180, ge=30, le=3600)  # a machine with nothing to do stops
    remote_lane_max_seconds: int = Field(default=14400, ge=1800, le=86400)  # RunPod removes it by then
    remote_lane_cpu_jobs: int = Field(default=2, ge=1, le=4)  # recordings at once on the CPU machine
    remote_diarization_model: str = "pyannote/speaker-diarization-community-1"
    remote_vosk_model: str = "vosk-model-hi-0.22"
    remote_cpu_workers: int = Field(default=4, ge=1, le=32)
    runpod_cpu_global_volume: str | None = None
    remote_model_cache: Path | None = None
    remote_vosk_cache_manifest: str | None = None
    remote_cut_workers: int = Field(default=4, ge=1, le=16)
    remote_upload_workers: int = Field(default=8, ge=1, le=16)
    remote_vosk_download_base: str = "https://alphacephei.com/vosk/models"
    remote_adc_json: SecretStr | None = None
    training_python: Path | None = None
    training_local_python: Path | None = REPO_ROOT / ".venv-training/bin/python"
    training_poll_seconds: int = Field(default=5, ge=2, le=60)
    training_prepare_timeout_seconds: int = Field(default=7200, ge=60)
    training_gpu_type: str = "NVIDIA RTX PRO 4000 Blackwell"
    training_runtime_dir: Path | None = None

    @property
    def training_runtime(self) -> Path:
        """Private runtime artifacts for database-owned training jobs."""
        return self.training_runtime_dir or self.data / "voice-training"

    @property
    def data(self) -> Path:
        return self.data_dir or self.home / "data"

    @property
    def categories_path(self) -> Path:
        return self.categories_file or self.home / "config" / "categories.yaml"

    @property
    def contract_dir(self) -> Path:
        """field-contract.json and collection-rules.txt, copied into every export."""
        return self.home / "config" / "dataset"

    @property
    def library(self) -> Path:
        """Where clip audio lives: <data>/library/<tenant>/<project>/audio/."""
        return self.data / "library"

    @property
    def log_dir(self) -> Path:
        return self.data / "logs"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


@contextmanager
def remote_adc() -> Iterator[None]:
    """Materialize a pod-injected ADC secret privately; Google SDKs still use standard ADC."""
    secret = get_settings().remote_adc_json
    if secret is None:
        yield
        return
    previous = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    with TemporaryDirectory(prefix="emotion-adc-") as directory:
        path = Path(directory) / "adc.json"
        path.touch(mode=0o600)
        path.write_text(secret.get_secret_value())
        os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = str(path)
        try:
            yield
        finally:
            if previous is None:
                os.environ.pop("GOOGLE_APPLICATION_CREDENTIALS", None)
            else:
                os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = previous
