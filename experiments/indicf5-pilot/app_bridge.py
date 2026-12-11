"""Isolated adapter from database-owned requests to the audited training runtime."""

import hashlib
import io
import json
import logging
import os
import shutil
import sys
import tarfile
from pathlib import Path
from types import SimpleNamespace

import control
import training_cli as cli
from contracts import REVISION
from training_contract import training_binding, validate_manifest


def request():
    return json.loads((control.OUTPUT / "app-request.json").read_text())


def prepare(value):
    plan = control.OUTPUT / "launch.json"
    if plan.exists():
        return  # Completed preparation survives a coordinator restart.
    if value.get("resume_uri") and not value.get("evaluation_checkpoints"):
        cli.resume(SimpleNamespace(run=value["resume_uri"]))
        return
    bucket = control.client().bucket(control.BUCKET)
    rows = []
    selected = value["records"]
    if value.get("evaluation_checkpoints"):
        selected = [
            item
            for item in selected
            if item["database_clip_id"] == value["reference_clip_id"]
        ]
    for index, item in enumerate(selected):
        rec = item["record"]
        uri = item["audio_uri"]
        if not uri.startswith("gs://" + control.BUCKET + "/"):
            raise ValueError("Input bucket mismatch")
        blob = bucket.blob(uri[len("gs://" + control.BUCKET + "/") :])
        blob.reload(timeout=30)
        if (
            rec["rights"]["status"] != "approved"
            or not rec["review"]["training_eligible"]
        ):
            raise ValueError("Input is not training eligible")
        rows.append(
            {
                "audio": f"clip-{index:06d}.wav",
                "clip_id": rec["clip_id"],
                "speaker_id": rec["speaker"]["speaker_id"],
                "text": rec["transcript"]["verbatim_text"],
                "sha256": rec["audio"]["sha256"],
                "duration_ms": round(rec["audio"]["duration_seconds"] * 1000),
                "split": "train",
                "gcs_object": blob.name,
                "generation": int(blob.generation),
            }
        )
    config = {
        "epochs": value.get("epochs", 1),
        "batch_size": value.get("batch_size", 4),
        "checkpoint_every": value.get("checkpoint_every", 100),
        "seed": 7934,
        "learning_rate": 1e-4,
        "warmup_updates": 30,
        "weight_decay": 0.01,
    }
    manifest = {
        "model": "ai4bharat/IndicF5",
        "revision": REVISION,
        "language": "hi-IN",
        "samples": rows,
        "shared_model": bool(value.get("shared_model")),
    }
    summary = validate_manifest(manifest, config)
    folder = control.OUTPUT / "training-cache"
    folder.mkdir(exist_ok=True)
    if shutil.disk_usage(folder).free < summary["disk_required_bytes"]:
        raise ValueError("Insufficient disk for input preparation")
    prefix = (
        "GPU_POC/training/indicf5-pilot/tenants/"
        + str(value["tenant_id"])
        + "/"
        + value["job_id"]
    )

    def progress(count, total):
        if count % 25 == 0 or count == total:
            control.write(
                control.OUTPUT / "app-state.json",
                {
                    "status": "preparing",
                    "worker": {
                        "step": "Validating and staging selected clips",
                        "completed": count,
                        "total": total,
                    },
                },
            )

    archives = cli.pack_inputs(
        bucket, rows, folder, prefix + "/inputs", progress=progress
    )
    mode = (
        "checkpoint_evaluation"
        if value.get("evaluation_checkpoints")
        else "finite_training"
    )
    spec = {
        "bucket": control.BUCKET,
        "input_prefix": prefix + "/inputs",
        "input_archives": archives,
        "manifest": manifest,
        "dataset_summary": summary,
        "reference_clip_id": value["reference_uid"],
        "speaker_references": [
            {"speaker_id": ref["speaker_key"], "speaker_name": ref["speaker_name"], "clip_id": ref["reference_uid"]}
            for ref in value.get("speaker_references", [])
            if not value.get("evaluation_checkpoints") or ref["reference_clip_id"] == value["reference_clip_id"]
        ],
        "sample_texts": value["sample_texts"],
        "implementation_sha256": cli.implementation_digest(),
        "image": cli.DEFAULT_IMAGE,
        "display_title": value["speaker_name"]
        + " · "
        + (
            "checkpoint comparison"
            if mode == "checkpoint_evaluation"
            else "voice training"
        ),
        "training": {
            "mode": mode,
            "optimizer": config,
            "review_each_checkpoint": False,
            "time_limit_removed_by_user": True,
            "progress_timeout_seconds": 1800,
        },
        "output_prefix": prefix,
        "application_job_id": value["job_id"],
        "recording_names": value["recording_names"],
    }
    if mode == "checkpoint_evaluation":
        spec.update(
            evaluation_checkpoints=value["evaluation_checkpoints"],
            evaluation_device="cpu" if value["environment"] == "local" else "cuda",
        )
    spec["binding"] = training_binding(spec)
    cli.publish_plan(spec, None, spec["image"])


def snapshot():
    status = control.OUTPUT / "status.json"
    plan_path = control.OUTPUT / "launch.json"
    state = json.loads(status.read_text()) if status.exists() else {}
    plan = json.loads(plan_path.read_text()) if plan_path.exists() else {}
    if plan:
        state["output_uri"] = "gs://" + control.BUCKET + "/" + plan["prefix"]
        state["plan"] = plan
        if request().get("environment") != "local":
            bucket = control.client().bucket(control.BUCKET)
            result = control.read_cloud(bucket, plan["prefix"] + "/result.json") or {}
            receipts = result.get("checkpoints", [])
            # Verify each new receipt's pair before cataloging, even before training completes.
            cached = control.OUTPUT / "catalog-receipts.json"
            prior = json.loads(cached.read_text()) if cached.exists() else []
            known = {r["update"] for r in prior}
            from tempfile import TemporaryDirectory

            from checkpoint_store import fetch_verified_pair

            for receipt in receipts:
                if receipt["update"] in known:
                    continue
                with TemporaryDirectory() as folder:
                    fetch_verified_pair(
                        bucket,
                        plan["prefix"],
                        receipt,
                        receipt["binding"],
                        Path(folder),
                    )
                prior.append({**receipt, "verified": True})
            control.write(cached, prior)
            state["receipts"] = prior
    control.write(control.OUTPUT / "app-state.json", state)


def local_evaluation():
    from checkpoint_evaluation import run
    from install_models import install
    from training_io import prepare_archives

    spec = json.loads((control.OUTPUT / "job-spec.json").read_text())
    root = control.OUTPUT / "local-results"
    root.mkdir(exist_ok=True)
    os.environ["INDICF5_MODEL_DIR"] = str(control.OUTPUT.parent / "local-model-cache")
    data = {
        "status": "running",
        "worker": {"status": "running", "samples": []},
        "provider": {"started_at": control.now()},
    }

    class Local:
        def __init__(self):
            self.spec = spec
            self.root = root
            self.bucket = control.client().bucket(control.BUCKET)

        def progress(self, step, **details):
            data["worker"].update(step=step, **details)
            control.write(control.OUTPUT / "app-state.json", data)

        def prepare_data(self):
            prepare_archives(self)

        def publish(self, path):
            if path.suffix == ".json" and "samples" in path.parts:
                data["worker"]["samples"].append(json.loads(path.read_text()))
                control.write(control.OUTPUT / "app-state.json", data)

    local = Local()
    install(local.progress)
    run(local)
    data["status"] = "completed"
    data["worker"].update(status="completed", step="Comparison completed")
    data["provider"]["ended_at"] = control.now()
    control.write(control.OUTPUT / "app-state.json", data)


def main():
    action = sys.argv[1]
    if action == "prepare":
        with control.operation_lock():
            prepare(request())
    elif action == "launch":
        control.launch(request()["gpu_type"])
    elif action == "sync":
        control.monitor_once()
    elif action == "cancel":
        plan = control.OUTPUT / "launch.json"
        if plan.exists():
            value = json.loads(plan.read_text())
            if value.get("attempted_at"):
                control.decide({"job_name": value["name"], "action": "stop"})
                control.monitor_once()
            else:
                value.update(status="cancelled", ended_at=control.now())
                control.write(plan, value)
    elif action == "local-evaluation":
        # Extract only the verified, locally prepared bundle; no arbitrary checkpoint code.
        plan = json.loads((control.OUTPUT / "launch.json").read_text())
        payload = (control.OUTPUT / "worker.tar.gz").read_bytes()
        if hashlib.sha256(payload).hexdigest() != plan["bundle_sha256"]:
            raise ValueError("Bundle checksum mismatch")
        runtime = control.OUTPUT / "local-runtime"
        runtime.mkdir(exist_ok=True)
        with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as archive:
            archive.extractall(runtime, filter="data")
        sys.path.insert(0, str(runtime))
        local_evaluation()
        return
    else:
        raise ValueError("Unknown training operation")
    snapshot()


if __name__ == "__main__":
    result = {"ok": False}
    try:
        main()
        result = {"ok": True}
    except Exception as exc:
        logging.getLogger(__name__).exception("Training operation failed")
        message = (
            str(exc)
            if isinstance(exc, ValueError)
            else "Training operation failed (" + type(exc).__name__ + ")"
        )
        result = {"ok": False, "error": message[:500]}
        print(json.dumps({"safe_error": message[:500]}))
    finally:
        control.write(control.OUTPUT / "operation-result.json", result)
    raise SystemExit(0 if result["ok"] else 1)
