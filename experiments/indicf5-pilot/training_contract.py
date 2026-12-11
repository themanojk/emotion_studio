"""Validated, reproducible settings for a speaker-labeled training job."""

import hashlib
import json
import math
import re
from pathlib import PurePosixPath

from contracts import REVISION
from pilot_data import group_samples


SCHEMA = 1


def fingerprint(value):
    return hashlib.sha256(
        json.dumps(
            value,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        ).encode()
    ).hexdigest()


def object_path(value):
    if not isinstance(value, str) or not value or value == ".":
        raise ValueError("Unsafe object path")
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or "\\" in value:
        raise ValueError("Unsafe object path")
    return str(path)


def parse_gcs(uri):
    if not isinstance(uri, str) or not uri.startswith("gs://"):
        raise ValueError("Use an authenticated gs:// bucket/object reference")
    bucket, separator, path = uri[5:].partition("/")
    if not separator or not bucket or not path or "?" in path or "#" in bucket:
        raise ValueError("Invalid Cloud Storage reference")
    return bucket, object_path(path.rstrip("/"))


def validate_config(config):
    limits = {
        "epochs": (1, 100),
        "batch_size": (1, 16),
        "checkpoint_every": (1, 10000),
        "seed": (0, 2**31 - 1),
        "warmup_updates": (1, 100000),
    }
    for key, (low, high) in limits.items():
        value = config.get(key)
        if type(value) is not int or not low <= value <= high:
            raise ValueError("Invalid training setting: " + key)
    for key, low, high in [("learning_rate", 1e-7, 1e-2), ("weight_decay", 0, 1)]:
        value = config.get(key)
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or not low <= value <= high
        ):
            raise ValueError("Invalid training setting: " + key)
    return dict(config)


def validate_manifest(manifest, config):
    validate_config(config)
    if manifest.get("revision") != REVISION:
        raise ValueError("Dataset targets a different base model")
    rows = manifest["samples"]
    groups = group_samples(rows, train_all=True)
    if len(groups) != 1 and not manifest.get("shared_model"):
        raise ValueError("Multiple speakers require explicit shared-model training")
    speakers = sorted({r["speaker_id"] for r in rows})
    ids = [r["clip_id"] for r in rows]
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate clip identity")
    duration = sum(r["duration_ms"] for r in rows) / 1000
    expected_bytes = sum(math.ceil(r["duration_ms"] * 48) + 4096 for r in rows)
    return {
        "clips": len(rows),
        "audio_seconds": duration,
        "speaker_id": speakers[0] if len(speakers) == 1 else "shared-" + fingerprint(speakers)[:24],
        "speaker_ids": speakers,
        "updates_per_epoch": math.ceil(len(rows) / config["batch_size"]),
        "total_updates": math.ceil(len(rows) / config["batch_size"]) * config["epochs"],
        "estimated_audio_bytes": expected_bytes,
        "disk_required_bytes": 2 * expected_bytes + 10 * 1024**3,
    }


def training_binding(spec):
    # Locations and attempts may change; data, implementation and optimizer settings may not.
    rows = [
        {
            k: r[k]
            for k in ("audio", "clip_id", "sha256", "text", "duration_ms", "speaker_id")
        }
        for r in spec["manifest"]["samples"]
    ]
    return fingerprint(
        {
            "schema": SCHEMA,
            **({"shared_model": True} if spec["manifest"].get("shared_model") else {}),
            "revision": REVISION,
            "image": spec.get("image"),
            "rows": rows,
            "config": spec["training"]["optimizer"],
            "implementation_sha256": spec["implementation_sha256"],
        }
    )


def validate_resume_receipt(receipt, binding):
    if receipt.get("schema") != SCHEMA or receipt.get("binding") != binding:
        raise ValueError(
            "Checkpoint belongs to different data, code or training settings"
        )
    if type(receipt.get("update")) is not int or receipt["update"] < 1:
        raise ValueError("Invalid checkpoint update")
    for name in ("adapter", "optimizer"):
        entry = receipt.get(name, {})
        if not re.fullmatch(
            r"checkpoints/update-[0-9]{8}\.(safetensors|state\.pt)",
            entry.get("path", ""),
        ):
            raise ValueError("Invalid checkpoint artifact path")
        if (
            not re.fullmatch(r"[0-9a-f]{64}", entry.get("sha256", ""))
            or type(entry.get("size_bytes")) is not int
            or entry["size_bytes"] <= 0
        ):
            raise ValueError("Invalid checkpoint integrity record")
    stem = f"checkpoints/update-{receipt['update']:08d}"
    if (
        receipt["adapter"]["path"] != stem + ".safetensors"
        or receipt["optimizer"]["path"] != stem + ".state.pt"
    ):
        raise ValueError("Checkpoint files disagree with update")
    return receipt
