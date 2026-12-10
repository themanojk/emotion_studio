"""Private, immutable GCS objects and a disposable local processing cache."""

from __future__ import annotations

import contextlib
import hashlib
import logging
import mimetypes
import os
import re
import shutil
import threading
from datetime import timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any
from urllib.parse import urlsplit

from .errors import UserError
from .settings import get_settings


class MediaStorageError(UserError):
    """Storage configuration or remote storage is unavailable."""


logger = logging.getLogger(__name__)


def digest_file(path: Path) -> str:
    """SHA-256 of file bytes, streamed without loading the recording into memory."""
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


_clients = threading.local()


def _client() -> Any:
    """One client per thread, kept: a new client fetches a new access token, a network round
    trip (or several) before every single upload or download."""
    from google.auth.exceptions import DefaultCredentialsError
    from google.cloud import storage

    project = get_settings().gcs_project
    kept = getattr(_clients, "by_project", None)
    if kept is None:
        kept = _clients.by_project = {}
    if project in kept:
        return kept[project]
    try:
        kept[project] = storage.Client(project=project)
        return kept[project]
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
    from google.api_core.exceptions import PreconditionFailed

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
    if path.stat().st_size > SMALL_UPLOAD and _exists(blob):
        _verify(blob, digest, path)  # don't send a large file only to have it refused
        _remember(uri, path)
        return uri
    blob.metadata = {"sha256": digest}
    blob.cache_control = "private, max-age=0, no-store"
    try:
        # create-only: one round trip for a new object; an existing key is verified instead
        blob.upload_from_filename(
            str(path),
            content_type=mimetypes.guess_type(path.name)[0] or "application/octet-stream",
            if_generation_match=0,
            timeout=300,
            checksum="auto",
        )
    except PreconditionFailed:
        # The exact immutable key exists already (stored before, or by another transaction).
        if not _exists(blob):
            raise MediaStorageError("GCS object vanished while being stored") from None
        _verify(blob, digest, path)
    _remember(uri, path)
    return uri


SMALL_UPLOAD = 5 * 1024 * 1024  # bytes: clips go straight to a create-only upload


def _exists(blob: Any) -> bool:
    from google.api_core.exceptions import NotFound

    try:
        blob.reload(timeout=60)
    except NotFound:
        return False
    return True


def _verify(blob: Any, digest: str, path: Path) -> None:
    if (blob.metadata or {}).get("sha256") != digest or blob.size != path.stat().st_size:
        raise MediaStorageError("Existing GCS object does not match its content-addressed key")


def _cache_path(uri: str) -> Path:
    return (
        get_settings().data / "media-cache" / f"{hashlib.sha256(uri.encode()).hexdigest()}{Path(uri).suffix}"
    )


def _remember(uri: str, path: Path) -> None:
    """Keep the file just stored in the media cache, so using it here never downloads it again."""
    dest = _cache_path(uri)
    if dest.is_file():
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + f".{os.getpid()}.{threading.get_ident()}.part")
    try:
        try:
            os.link(path, tmp)
        except OSError:
            shutil.copyfile(path, tmp)
        tmp.replace(dest)
    except OSError:
        logger.warning("could not cache %s", path, exc_info=True)
        tmp.unlink(missing_ok=True)


def store_tree(folder: Path, prefix: str) -> str:
    """Upload a folder as it is (its own file names, not content addresses), for readers that
    want plain paths, such as a training job pointed at a dataset package. Create-only: a file
    already there with the same name is kept. Returns the folder's gs:// URI."""
    from google.api_core.exceptions import PreconditionFailed

    settings = get_settings()
    root = f"{settings.gcs_prefix.strip('/')}/{prefix.strip('/')}/{folder.name}"
    files = sorted(p for p in folder.rglob("*") if p.is_file())

    def put(path: Path) -> None:
        blob = _blob(f"gs://{settings.gcs_bucket}/{root}/{path.relative_to(folder).as_posix()}")
        blob.cache_control = "private, max-age=0, no-store"
        with contextlib.suppress(PreconditionFailed):  # uploaded by an earlier attempt
            blob.upload_from_filename(
                str(path),
                content_type=mimetypes.guess_type(path.name)[0] or "application/octet-stream",
                if_generation_match=0,
                timeout=300,
                checksum="auto",
            )

    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=16) as pool:
        list(pool.map(put, files))
    logger.info("uploaded %d files of %s to gs://%s/%s/", len(files), folder.name, settings.gcs_bucket, root)
    return f"gs://{settings.gcs_bucket}/{root}/"


def console_url(uri: str) -> str:
    """The Google Cloud console page of a gs:// object or folder (opens for people with access)."""
    parsed = urlsplit(uri)
    path = parsed.path.lstrip("/")
    if path.endswith("/"):
        return f"https://console.cloud.google.com/storage/browser/{parsed.netloc}/{path}"
    return f"https://console.cloud.google.com/storage/browser/_details/{parsed.netloc}/{path}"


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
    dest = _cache_path(value)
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
