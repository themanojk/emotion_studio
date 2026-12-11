"""Generation-pinned inputs and verified artifacts restricted to the remote output folder."""

from __future__ import annotations

import hashlib
import json
from contextlib import suppress
from datetime import timedelta
from pathlib import Path
from typing import Any

from google.api_core.exceptions import NotFound, PreconditionFailed

from .media import _client, digest_file
from .remote_contract import Artifact, ObjectRef, canonical_gcs_uri
from .settings import get_settings


class RemoteStorage:
    """Use ADC; never change bucket policy or publish an object."""

    def __init__(self, client: Any = None) -> None:
        self.client = client if client is not None else _client()

    def blob(self, uri: str, generation: int | None = None) -> Any:
        uri = canonical_gcs_uri(uri, get_settings().gcs_bucket)
        bucket, _, name = uri[5:].partition("/")
        return self.client.bucket(bucket).blob(name, generation=generation)

    def check_output(self, uri: str) -> None:
        settings = get_settings()
        root = f"gs://{settings.gcs_bucket}/{settings.remote_output_prefix.strip('/')}/"
        if not uri.startswith(root) or not uri[len(root) :] or "/../" in uri:
            raise ValueError("Remote artifacts must stay inside the configured output folder")

    def progress_url(self, uri: str) -> str:
        """Sign a temporary PUT for one bootstrap checkpoint, never arbitrary bucket writes."""
        from google.auth.transport.requests import Request

        self.check_output(uri)
        if not uri.endswith("/bootstrap.json"):
            raise ValueError("Bootstrap writes must target their dedicated checkpoint")
        settings = get_settings()
        blob = self.blob(uri)
        options: dict[str, Any] = {}
        if settings.gcs_signer_email:
            credentials = self.client._credentials
            credentials.refresh(Request())
            options = {"service_account_email": settings.gcs_signer_email, "access_token": credentials.token}
        return str(
            blob.generate_signed_url(
                version="v4",
                expiration=timedelta(seconds=settings.remote_stage_timeout_seconds + 300),
                method="PUT",
                content_type="application/json",
                **options,
            )
        )

    def pin(self, uri: str) -> ObjectRef:
        blob = self.blob(uri)
        blob.reload(timeout=60)
        return ObjectRef(uri=uri, generation=int(blob.generation), size_bytes=int(blob.size))

    def download(self, ref: ObjectRef, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".part")
        try:
            self.blob(ref.uri, ref.generation).download_to_filename(
                str(tmp), if_generation_match=ref.generation, timeout=300, checksum="auto"
            )
            if tmp.stat().st_size != ref.size_bytes:
                raise ValueError("Source size differs from the pinned object")
            if isinstance(ref, Artifact) and digest_file(tmp) != ref.sha256:
                raise ValueError("Artifact checksum mismatch")
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)

    def read_json(self, uri: str) -> dict[str, Any] | None:
        try:
            blob = self.blob(uri)
            blob.reload(timeout=60)
            if blob.size > 64 * 1024 * 1024:
                raise ValueError("Manifest exceeds size limit")
            value = json.loads(blob.download_as_bytes(if_generation_match=blob.generation, timeout=60))
            if not isinstance(value, dict):
                raise ValueError("Expected a JSON object")
            return value
        except NotFound:
            return None

    def record_uris(self, prefix: str) -> set[str]:
        """List existing clip checkpoints once, avoiding a remote miss for every new clip."""
        self.check_output(prefix)
        if not prefix.endswith("/clips/"):
            raise ValueError("Checkpoint inventory must be scoped to a job's clips folder")
        bucket, _, name = prefix[5:].partition("/")
        return {
            f"gs://{bucket}/{blob.name}"
            for blob in self.client.list_blobs(bucket, prefix=name)
            if blob.name.endswith("/record.json")
        }

    def recordings(self) -> list[dict[str, Any]]:
        """List media in the explicitly configured input folder, excluding output artifacts."""
        settings = get_settings()
        prefix = settings.remote_recording_prefix.strip("/") + "/"
        if prefix == "/" or prefix.startswith(settings.remote_output_prefix.strip("/") + "/"):
            raise ValueError("Recording input folder must be separate from generated outputs")
        extensions = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".mp4", ".webm"}
        return [
            {
                "uri": f"gs://{settings.gcs_bucket}/{blob.name}",
                "file_name": Path(blob.name).name,
                "size_bytes": int(blob.size),
                "generation": int(blob.generation),
            }
            for blob in self.client.list_blobs(settings.gcs_bucket, prefix=prefix, max_results=500)
            if Path(blob.name).suffix.lower() in extensions
        ]

    def verify(self, artifact: Artifact) -> None:
        self.check_output(artifact.uri)
        blob = self.blob(artifact.uri, artifact.generation)
        blob.reload(timeout=60)
        if blob.size != artifact.size_bytes or (blob.metadata or {}).get("sha256") != artifact.sha256:
            raise ValueError("Artifact metadata verification failed")

    def put_file(self, uri: str, path: Path, content_type: str) -> Artifact:
        self.check_output(uri)
        digest = digest_file(path)
        blob = self.blob(uri)
        blob.metadata = {"sha256": digest}
        blob.cache_control = "private, no-store"
        with suppress(PreconditionFailed):
            blob.upload_from_filename(
                str(path), content_type=content_type, if_generation_match=0, timeout=300, checksum="auto"
            )
        blob.reload(timeout=60)
        artifact = Artifact(
            uri=uri, generation=int(blob.generation), size_bytes=path.stat().st_size, sha256=digest
        )
        self.verify(artifact)
        return artifact

    def put_json(self, uri: str, value: dict[str, Any], *, mutable: bool = False) -> Artifact:
        self.check_output(uri)
        data = json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()
        digest = hashlib.sha256(data).hexdigest()
        blob = self.blob(uri)
        generation = 0
        if mutable:
            try:
                blob.reload(timeout=60)
                generation = int(blob.generation)
            except NotFound:
                pass
        blob.metadata = {"sha256": digest}
        blob.cache_control = "private, no-store"
        try:
            blob.upload_from_string(
                data,
                content_type="application/json",
                if_generation_match=generation,
                timeout=60,
                checksum="auto",
            )
        except PreconditionFailed:
            if mutable:
                raise ValueError("Concurrent progress writers detected") from None
        blob.reload(timeout=60)
        artifact = Artifact(uri=uri, generation=int(blob.generation), size_bytes=len(data), sha256=digest)
        self.verify(artifact)
        return artifact
