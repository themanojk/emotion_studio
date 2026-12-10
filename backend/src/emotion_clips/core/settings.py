"""All configuration in one place. Values come from environment variables prefixed
EMOTION_CLIPS_ (or the repo's .env file), with defaults for a local Mac setup."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field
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
