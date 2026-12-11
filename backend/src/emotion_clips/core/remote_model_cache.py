"""Persistent Vosk archives with resumable transfers and explicit preparation progress."""

from __future__ import annotations

import json
import re
import shutil
import urllib.request
import zipfile
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from .media import digest_file
from .remote_contract import Artifact
from .remote_storage import RemoteStorage
from .settings import get_settings


def cached_model(name: str, report: Callable[..., Any]) -> Path:
    """Reuse an extracted model; only publish readiness after ZIP integrity and layout checks."""
    if Path(name).is_dir():
        return Path(name)
    if not re.fullmatch(r"vosk-model-[A-Za-z0-9_.-]+", name):
        raise ValueError("Invalid Vosk model name")
    settings = get_settings()
    root = settings.remote_model_cache or settings.data / "models"
    root.mkdir(parents=True, exist_ok=True)
    target = root / name
    receipt = root / f"{name}.ready.json"
    required = ("am/final.mdl", "conf/model.conf")
    if settings.remote_vosk_cache_manifest:
        return _gcs_model(name, root, settings.remote_vosk_cache_manifest, report)
    if receipt.is_file() and all((target / file).is_file() for file in required):
        report("Using cached transcription model", force=True, model_cache_hit=True)
        return target
    archive = root / f"{name}.zip"
    partial = root / f"{name}.zip.part"
    if not archive.is_file():
        offset = partial.stat().st_size if partial.exists() else 0
        request = urllib.request.Request(
            f"{settings.remote_vosk_download_base}/{name}.zip",
            headers={"Range": f"bytes={offset}-"} if offset else {},
        )
        report("Downloading transcription model", force=True, model_cache_hit=False)
        with urllib.request.urlopen(request, timeout=60) as response:
            append = offset > 0 and response.status == 206
            if append and not response.headers.get("Content-Range", "").startswith(f"bytes {offset}-"):
                raise ValueError("Model server returned an unexpected resume offset")
            if not append:
                offset = 0
            length = response.headers.get("Content-Length")
            total = offset + int(length) if length else None
            received = offset
            with partial.open("ab" if append else "wb") as output:
                while chunk := response.read(1024 * 1024):
                    output.write(chunk)
                    received += len(chunk)
                    report(
                        "Downloading transcription model",
                        received,
                        total,
                        "bytes",
                        downloaded_bytes=received,
                        download_total_bytes=total,
                    )
            if total is not None and received != total:
                raise ValueError("Model download incomplete; partial data retained for retry")
        partial.replace(archive)
    report("Verifying transcription archive", force=True)
    try:
        with zipfile.ZipFile(archive) as zipped:
            if zipped.testzip() is not None:
                raise ValueError("Model archive failed CRC verification")
            for item in zipped.infolist():
                parts = Path(item.filename).parts
                if not parts or parts[0] != name or ".." in parts or Path(item.filename).is_absolute():
                    raise ValueError("Unsafe model archive path")
            report("Extracting transcription model", force=True)
            with TemporaryDirectory(prefix=f".{name}-", dir=root) as temp:
                zipped.extractall(temp)
                unpacked = Path(temp) / name
                if not all((unpacked / file).is_file() for file in required):
                    raise ValueError("Model archive is missing required files")
                if target.exists():
                    shutil.rmtree(target)
                unpacked.replace(target)
    except zipfile.BadZipFile:
        archive.unlink(missing_ok=True)
        raise
    pending_receipt = receipt.with_suffix(".pending.json")
    pending_receipt.write_text(json.dumps({"model": name, "archive_sha256": digest_file(archive)}))
    pending_receipt.replace(receipt)
    report("Transcription model cache ready", force=True)
    return target


def _gcs_model(name: str, root: Path, manifest_uri: str, report: Callable[..., Any]) -> Path:
    """Stage locally, then copy closed files to object-backed storage; no POSIX rename or chmod."""
    store = RemoteStorage()
    store.check_output(manifest_uri)
    manifest = store.read_json(manifest_uri)
    if not manifest or manifest.get("model") != name:
        raise ValueError("GCS model manifest is missing or names another model")
    artifact = Artifact.model_validate(manifest["archive"])
    store.verify(artifact)
    target = root / f"{name}-{artifact.sha256[:16]}"
    receipt = target / "cache-ready.json"
    if receipt.is_file():
        saved = json.loads(receipt.read_text())
        if (
            saved.get("archive_sha256") == artifact.sha256
            and saved.get("files")
            and all(
                (target / file).is_file() and (target / file).stat().st_size == size
                for file, size in saved["files"].items()
            )
        ):
            report("Using cached transcription model", force=True, model_cache_hit=True)
            return target
    with TemporaryDirectory(prefix="vosk-cache-") as directory:
        local = Path(directory)
        archive = local / "model.zip"
        report("Copying transcription model from GCS", force=True, model_cache_hit=False)
        store.download(artifact, archive)
        if digest_file(archive) != artifact.sha256:
            raise ValueError("GCS model checksum mismatch")
        report("Verifying transcription archive", force=True)
        with zipfile.ZipFile(archive) as zipped:
            if zipped.testzip() is not None:
                raise ValueError("Model archive failed CRC verification")
            for item in zipped.infolist():
                parts = Path(item.filename).parts
                if not parts or parts[0] != name or ".." in parts or Path(item.filename).is_absolute():
                    raise ValueError("Unsafe model archive path")
            report("Extracting transcription model", force=True)
            zipped.extractall(local)
        unpacked = local / name
        if not all((unpacked / file).is_file() for file in ("am/final.mdl", "conf/model.conf")):
            raise ValueError("Model archive is missing required files")
        files = sorted(path for path in unpacked.rglob("*") if path.is_file())
        total = sum(path.stat().st_size for path in files)
        completed = 0
        sizes = {}
        report("Saving model to persistent storage", 0, total, "bytes", force=True)
        for source in files:
            relative = source.relative_to(unpacked)
            destination = target / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, destination)
            size = source.stat().st_size
            if destination.stat().st_size != size:
                raise ValueError("Persistent model file was truncated")
            sizes[str(relative)] = size
            completed += size
            report("Saving model to persistent storage", completed, total, "bytes")
        receipt.write_text(json.dumps({"model": name, "archive_sha256": artifact.sha256, "files": sizes}))
    report("Transcription model cache ready", force=True)
    return target
