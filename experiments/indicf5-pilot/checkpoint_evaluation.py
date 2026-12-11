"""Matched inference for verified checkpoint selections on local CPU or cloud GPU."""

import hashlib
import json

from contracts import REVISION
from model_loader import load_model
from runner import write_json
from safetensors import safe_open
from trainer import install_adapters, restore
from training_inference import generate_samples


def run(cloud):
    spec = cloud.spec
    device = spec.get("evaluation_device", "cuda")
    if device not in {"cuda", "cpu"}:
        raise ValueError("Unsupported inference device")
    cloud.progress("Loading IndicF5 for checkpoint comparison")
    model = load_model()
    model.cfm.to(device)
    model.vocoder.to(device)
    cloud.prepare_data()
    parameters = install_adapters(model.cfm)
    references = [spec["manifest"]["samples"][0]] * len(spec["sample_texts"])
    samples = []
    for entry in spec["evaluation_checkpoints"]:
        cloud.progress("Verifying selected checkpoint", checkpoint_id=entry["id"])
        bucket, _, name = entry["adapter_uri"][5:].partition("/")
        if bucket != spec["bucket"]:
            raise ValueError("Checkpoint bucket mismatch")
        path = cloud.root / (entry["id"] + ".safetensors")
        cloud.bucket.blob(name).download_to_filename(
            str(path), timeout=120, checksum="auto"
        )
        if hashlib.sha256(path.read_bytes()).hexdigest() != entry["sha256"]:
            raise ValueError("Checkpoint checksum mismatch")
        with safe_open(path, framework="pt") as handle:
            metadata = handle.metadata()
        speaker_ids = json.loads(metadata.get("speaker_ids", "[]")) or [metadata.get("speaker_id")]
        if (
            metadata.get("base_revision") != REVISION
            or references[0]["speaker_id"] not in speaker_ids
        ):
            raise ValueError("Checkpoint model or speaker mismatch")
        if restore(path, parameters, metadata) != entry["update"]:
            raise ValueError("Checkpoint update mismatch")

        def publish(sample, entry=entry):
            if sample.suffix == ".json":
                value = json.loads(sample.read_text())
                value.update(
                    checkpoint_id=entry["id"],
                    display_label="Checkpoint at step " + str(entry["update"]),
                )
                write_json(sample, value)
            cloud.publish(sample)

        rows = generate_samples(
            model,
            cloud.root,
            "checkpoint-" + entry["id"],
            references[0]["speaker_id"],
            references,
            spec["sample_texts"],
            entry["sha256"],
            cloud.progress,
            publish,
            device=device,
            minimum_seconds=0.5,
        )
        for row in rows:
            row.update(
                checkpoint_id=entry["id"],
                display_label="Checkpoint at step " + str(entry["update"]),
            )
        samples.extend(rows)
    write_json(
        cloud.root / "result.json",
        {"status": "completed", "samples": samples, "training_updates": 0},
    )
    cloud.publish(cloud.root / "result.json")
    return "completed"
