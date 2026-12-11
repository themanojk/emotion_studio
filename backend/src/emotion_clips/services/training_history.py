"""Register verified historical pilot weights without running models or changing artifacts."""

from __future__ import annotations

import hashlib
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from ..core.remote_storage import RemoteStorage
from ..core.settings import get_settings
from ..db.models import Clip, Project, Source, Tenant, VoiceCheckpoint, VoiceTrainingJob
from .training import snapshot_record

logger = logging.getLogger(__name__)


def _verified(blob: Any) -> tuple[str, str, dict[str, Any]]:
    blob.reload(timeout=30)
    if blob.size > 16 * 1024 * 1024:
        raise ValueError("Historical adapter exceeds expected size")
    data = blob.download_as_bytes(if_generation_match=blob.generation, timeout=60)
    checksum = hashlib.sha256(data).hexdigest()
    if (blob.metadata or {}).get("sha256") != checksum:
        raise ValueError("Historical adapter integrity metadata mismatch")
    header_size = int.from_bytes(data[:8], "little")
    if not 0 < header_size <= 1024 * 1024:
        raise ValueError("Invalid adapter header")
    metadata = json.loads(data[8 : 8 + header_size]).get("__metadata__", {})
    return blob.name, checksum, metadata


def register_history(s: Session, tenant: Tenant) -> dict[str, int]:
    """Import only local pilot manifests whose clips map to this tenant's database."""
    folder = get_settings().home / "outputs/indicf5-pilot"
    paths = [folder / "job-spec.json", *sorted((folder / "attempts").glob("*/job-spec.json"))]
    store = RemoteStorage()
    bucket = store.client.bucket(get_settings().gcs_bucket)
    registered = 0
    attempts = 0
    for path in paths:
        if not path.exists():
            continue
        spec = json.loads(path.read_text())
        mode = spec.get("training", {}).get("mode")
        if mode in {"inference_comparison", "checkpoint_evaluation"}:
            continue
        rows = spec.get("manifest", {}).get("samples", [])
        if not rows:
            continue
        clips = s.scalars(
            select(Clip)
            .join(Source)
            .join(Project)
            .where(Project.tenant_id == tenant.id, Clip.uid.in_([v["clip_id"] for v in rows]))
            .options(selectinload(Clip.source), selectinload(Clip.speaker), selectinload(Clip.spans))
        ).all()
        by_uid = {c.uid: c for c in clips}
        if not by_uid:
            continue
        prefix = spec["output_prefix"]
        if not prefix.startswith("GPU_POC/training/indicf5-pilot/"):
            continue
        blobs = [
            blob
            for blob in bucket.list_blobs(prefix=prefix + "/checkpoints/")
            if blob.name.endswith(".safetensors")
        ]
        if not blobs:
            continue
        with ThreadPoolExecutor(max_workers=8) as pool:
            verified = list(pool.map(_verified, blobs))
        groups: dict[str, list[tuple[str, str, dict[str, Any]]]] = {}
        for entry in verified:
            metadata = entry[2]
            key = (
                metadata.get("speaker_id", "")
                + "/"
                + metadata.get("delivery_label", metadata.get("delivery", "neutral"))
            )
            groups.setdefault(key, []).append(entry)
        for key, entries in groups.items():
            speaker_key = entries[0][2].get("speaker_id")
            selected = [row for row in rows if row["speaker_id"] == speaker_key and row["clip_id"] in by_uid]
            if not selected:
                continue
            selected_clips = [by_uid[row["clip_id"]] for row in selected]
            if len({c.source.project_id for c in selected_clips}) != 1:
                continue
            job_id = hashlib.sha256((prefix + "/" + key).encode()).hexdigest()[:32]
            if s.get(VoiceTrainingJob, job_id):
                continue
            reference = next((row for row in selected if 5000 <= row["duration_ms"] <= 10000), selected[0])
            ref_clip = by_uid[reference["clip_id"]]
            voice = selected_clips[0].speaker
            records = []
            for row, clip in zip(selected, selected_clips, strict=True):
                record = snapshot_record(clip)
                record["audio"]["sha256"] = row["sha256"]
                record["transcript"]["verbatim_text"] = row["text"]
                records.append(
                    {
                        "record": record,
                        "audio_uri": "gs://" + spec["bucket"] + "/" + row["gcs_object"],
                        "source_id": clip.source_id,
                        "database_clip_id": clip.id,
                        "revision": clip.revision,
                    }
                )
            names = list(dict.fromkeys(c.source.file_name for c in selected_clips))
            source_ids = list(dict.fromkeys(c.source_id for c in selected_clips))
            plan_path = path.parent / "launch.json"
            plan = json.loads(plan_path.read_text()) if plan_path.exists() else {}
            status = "completed" if plan.get("status") == "completed" else "stopped"
            value = {
                "legacy": True,
                "tenant_id": tenant.id,
                "source_ids": source_ids,
                "speaker_id": voice.id if voice else None,
                "speaker_key": speaker_key,
                "speaker_name": (voice.name or voice.key) if voice else speaker_key,
                "recording_names": names,
                "records": records,
                "reference_clip_id": ref_clip.id,
                "reference_uid": ref_clip.uid,
                "reference_text": reference["text"],
                "reference_uri": "gs://" + spec["bucket"] + "/" + reference["gcs_object"],
                "audio_seconds": sum(row["duration_ms"] for row in selected) / 1000,
                "clip_snapshot": [
                    {
                        "clip_id": c.id,
                        "source_id": c.source_id,
                        "sha256": row["sha256"],
                        "revision": c.revision,
                    }
                    for c, row in zip(selected_clips, selected, strict=True)
                ],
                "environment": "cloud",
                "epochs": 1,
                "sample_texts": spec.get("sample_texts", []),
            }
            job = VoiceTrainingJob(
                id=job_id,
                project_id=selected_clips[0].source.project_id,
                kind="training",
                status=status,
                spec=value,
                state={
                    "output_uri": "gs://" + spec["bucket"] + "/" + prefix,
                    "provider": {
                        "started_at": plan.get("attempted_at"),
                        "ended_at": plan.get("ended_at"),
                        "gpu": plan.get("gpu"),
                    },
                },
                progress={
                    "step": "Historical pilot · verified checkpoint import",
                    "optimizer_updates": max(int(v[2]["steps"]) for v in entries),
                },
            )
            s.add(job)
            s.flush()
            attempts += 1
            used = set()
            for name, checksum, metadata in entries:
                step = int(metadata["steps"])
                if step in used:
                    continue
                used.add(step)
                identity = hashlib.sha256((name + checksum).encode()).hexdigest()[:32]
                state_name = name.removesuffix(".safetensors") + ".state.pt"
                optimizer_uri = (
                    "gs://" + spec["bucket"] + "/" + state_name
                    if bucket.blob(state_name).exists(timeout=20)
                    else None
                )
                s.add(
                    VoiceCheckpoint(
                        id=identity,
                        job_id=job_id,
                        update=step,
                        adapter_uri="gs://" + spec["bucket"] + "/" + name,
                        adapter_sha256=checksum,
                        optimizer_uri=optimizer_uri,
                        receipt={
                            "verified": True,
                            "legacy": True,
                            "metadata": metadata,
                            "counter": "saved training step",
                        },
                    )
                )
                registered += 1
    s.flush()
    return {"historical_jobs": attempts, "verified_checkpoints": registered}
