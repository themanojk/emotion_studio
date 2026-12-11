"""Immutable checkpoint pairs, read-back verification and a receipt-last commit."""

import hashlib
import json
from pathlib import Path

from training_contract import validate_resume_receipt


def digest(path):
    value = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


def commit(cloud, adapter, optimizer, binding, update, epoch, batch, loss):
    receipt = {
        "schema": 1,
        "binding": binding,
        "update": update,
        "epoch": epoch,
        "batch": batch,
        "loss": loss,
    }
    for key, path in [("adapter", adapter), ("optimizer", optimizer)]:
        cloud.publish(path)
        relative = path.relative_to(cloud.root).as_posix()
        blob = cloud.bucket.blob(cloud.spec["output_prefix"] + "/" + relative)
        verified = path.with_suffix(path.suffix + ".verify")
        try:
            blob.download_to_filename(str(verified), timeout=120, checksum="auto")
            if digest(verified) != digest(path):
                raise ValueError("Cloud checkpoint read-back checksum mismatch")
        finally:
            verified.unlink(missing_ok=True)
        receipt[key] = {
            "path": relative,
            "sha256": digest(path),
            "size_bytes": path.stat().st_size,
        }
    validate_resume_receipt(receipt, binding)
    path = cloud.root / "checkpoints" / f"update-{update:08d}.json"
    path.write_text(json.dumps(receipt, allow_nan=False))
    cloud.publish(path)  # Only this receipt makes the pair eligible for resume.
    pointer = {
        "schema": 1,
        "binding": binding,
        "receipt_path": path.relative_to(cloud.root).as_posix(),
        "receipt_sha256": digest(path),
        "update": update,
    }
    blob = cloud.bucket.blob(cloud.spec["output_prefix"] + "/latest-checkpoint.json")
    # An output prefix has one worker. Conditional writes reject competing writers.
    from google.api_core.exceptions import NotFound

    generation = 0
    try:
        blob.reload(timeout=30)
        generation = int(blob.generation)
        previous = json.loads(blob.download_as_bytes(timeout=30))
        if previous["binding"] != binding or previous["update"] >= update:
            raise ValueError(
                "Checkpoint pointer would overwrite another writer or regress"
            )
    except NotFound:
        pass
    blob.upload_from_string(
        json.dumps(pointer),
        content_type="application/json",
        if_generation_match=generation,
        timeout=30,
    )
    return receipt


def fetch_verified_pair(bucket, prefix, receipt, binding, directory):
    validate_resume_receipt(receipt, binding)
    directory.mkdir(parents=True, exist_ok=True)
    paths = {}
    for key in ("adapter", "optimizer"):
        entry = receipt[key]
        path = directory / Path(entry["path"]).name
        bucket.blob(prefix + "/" + entry["path"]).download_to_filename(
            str(path), timeout=120, checksum="auto"
        )
        if (
            path.stat().st_size != entry["size_bytes"]
            or digest(path) != entry["sha256"]
        ):
            raise ValueError("Resume artifact checksum mismatch")
        paths[key] = path
    return paths


def discover(bucket, prefix, binding):
    """Select a verified complete receipt, falling back past corrupt/incomplete newer pairs."""
    import re

    candidates = []
    for blob in bucket.list_blobs(prefix=prefix + "/checkpoints/"):
        match = re.fullmatch(
            re.escape(prefix) + r"/checkpoints/update-([0-9]{8})\.json", blob.name
        )
        if match:
            candidates.append((int(match[1]), blob))
    import tempfile

    rejected = []
    for update, blob in sorted(candidates, reverse=True, key=lambda x: x[0]):
        try:
            receipt = json.loads(blob.download_as_bytes(timeout=30))
            validate_resume_receipt(receipt, binding)
            if receipt["update"] != update:
                raise ValueError("Receipt filename disagrees")
            with tempfile.TemporaryDirectory() as folder:
                fetch_verified_pair(bucket, prefix, receipt, binding, Path(folder))
            return receipt, rejected
        except (ValueError, KeyError, json.JSONDecodeError):
            rejected.append(update)
        except Exception as exc:
            from google.api_core.exceptions import NotFound

            if isinstance(exc, NotFound):
                rejected.append(update)
            else:
                raise  # Access or network errors must not masquerade as a corrupt checkpoint.
    raise ValueError(
        "No verified complete checkpoint exists for these exact training inputs"
    )
