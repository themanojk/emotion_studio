"""Private, immutable GCS objects and a disposable local processing cache."""

from __future__ import annotations

import hashlib
import mimetypes
import re
from datetime import timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any
from urllib.parse import urlsplit

from .errors import UserError
from .settings import get_settings


class MediaStorageError(UserError):
    """Storage configuration or remote storage is unavailable."""


def digest_file(path: Path) -> str:
    """SHA-256 of file bytes, streamed without loading the recording into memory."""
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _client() -> Any:
    from google.auth.exceptions import DefaultCredentialsError
    from google.cloud import storage

    try:
        return storage.Client(project=get_settings().gcs_project)
    except DefaultCredentialsError as exc:
        raise MediaStorageError(
            "Application Default Credentials are missing; see docs/media-storage.md"
        ) from exc


def _blob(uri: str) -> Any:
    parsed = urlsplit(uri)
    if parsed.scheme != "gs" or parsed.netloc != get_settings().gcs_bucket or not parsed.path[1:]:
        raise MediaStorageError("Media URI is outside the configured private bucket")
    return _client().bucket(parsed.netloc).blob(parsed.path[1:])


def store_file(path: Path, prefix: str, original_name: str | None = None) -> str:
    """Store once using a content-addressed key; never overwrite or make objects public."""
    from google.api_core.exceptions import NotFound, PreconditionFailed

    settings = get_settings()
    if settings.media_storage == "local":
        return str(path.resolve())
    digest = digest_file(path)
    root = settings.gcs_prefix.strip("/")
    stem = (
        re.sub(r"[^A-Za-z0-9._ -]+", "_", Path(original_name).stem).strip(" .")[:150] if original_name else ""
    )
    filename = f"{stem}-{digest}" if stem else digest
    uri = f"gs://{settings.gcs_bucket}/{root}/{prefix}/{filename}{path.suffix.lower()}"
    blob = _blob(uri)
    try:
        blob.reload(timeout=60)
    except NotFound:
        blob.metadata = {"sha256": digest}
        blob.cache_control = "private, max-age=0, no-store"
        try:
            blob.upload_from_filename(
                str(path),
                content_type=mimetypes.guess_type(path.name)[0] or "application/octet-stream",
                if_generation_match=0,
                timeout=300,
                checksum="auto",
            )
            return uri
        except PreconditionFailed:
            # Another transaction wrote this exact immutable key. Verify before reusing it.
            blob.reload(timeout=60)
    if (blob.metadata or {}).get("sha256") != digest or blob.size != path.stat().st_size:
        raise MediaStorageError("Existing GCS object does not match its content-addressed key")
    return uri


def signed_url(uri: str) -> str:
    """Issue a short-lived V4 GET URL via ADC signing or IAM signBlob."""
    from google.auth.credentials import Signing
    from google.auth.transport.requests import Request

    settings = get_settings()
    blob = _blob(uri)
    credentials = blob.bucket.client._credentials
    options: dict[str, Any] = {}
    if settings.gcs_signer_email:
        credentials.refresh(Request())
        options = {"service_account_email": settings.gcs_signer_email, "access_token": credentials.token}
    elif not isinstance(credentials, Signing):
        raise MediaStorageError(
            "ADC can access storage but cannot sign playback URLs. Set EMOTION_CLIPS_GCS_SIGNER_EMAIL "
            "and grant iam.serviceAccounts.signBlob on that account, or use impersonated ADC."
        )
    return str(
        blob.generate_signed_url(
            version="v4", expiration=timedelta(seconds=settings.signed_url_seconds), method="GET", **options
        )
    )


def local_media(value: str) -> Path:
    """Resolve local files or atomically hydrate an immutable GCS object into the cache."""
    if not value.startswith("gs://"):
        path = Path(value)
        return path if path.is_absolute() else get_settings().data / path
    key = hashlib.sha256(value.encode()).hexdigest()
    dest = get_settings().data / "media-cache" / f"{key}{Path(value).suffix}"
    expected = Path(value).stem.rsplit("-", 1)[-1]
    if len(expected) != 64 or any(c not in "0123456789abcdef" for c in expected):
        raise MediaStorageError("GCS media key is not content-addressed")
    if dest.is_file() and digest_file(dest) == expected:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=dest.parent, suffix=".part", delete=False) as stream:
        tmp = Path(stream.name)
    try:
        _blob(value).download_to_filename(str(tmp), timeout=300, checksum="auto")
        if digest_file(tmp) != expected:
            raise MediaStorageError("Downloaded media failed SHA-256 verification")
        tmp.replace(dest)
    finally:
        tmp.unlink(missing_ok=True)
    return dest
