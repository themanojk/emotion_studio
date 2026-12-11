"""Prepare, explicitly launch or resume a finite IndicF5 training job."""

import argparse
import hashlib
import io
import json
import shutil
import subprocess
import tarfile
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import requests

from control import (
    OUTPUT,
    HERE,
    BUCKET,
    SOURCE_REVISION,
    client,
    now,
    write,
    RunPod,
    launch,
)
from contracts import REVISION
from checkpoint_store import discover
from prepare_denoised_training import verified_upload
from prepare_inference_audit import official_module
from training_contract import (
    fingerprint,
    object_path,
    parse_gcs,
    training_binding,
    validate_manifest,
)
from training_io import check_audio

MODULES = (
    "contracts.py",
    "model_loader.py",
    "trainer.py",
    "runner.py",
    "delivery.py",
    "pilot_data.py",
    "cloud_runtime.py",
    "install_models.py",
    "iterative.py",
    "training_contract.py",
    "checkpoint_store.py",
    "training_io.py",
    "batch_training.py",
    "training_inference.py",
    "inference_audit_run.py",
    "worker_watchdog.py",
    "checkpoint_evaluation.py",
)
DEFAULT_IMAGE = "runpod/pytorch@sha256:4d1721e62b56d345c83b4fd6090664be6daf9312caab5b2e76f23d8231941851"
TRAINING_MODULES = (
    "trainer.py",
    "runner.py",
    "iterative.py",
    "batch_training.py",
    "training_contract.py",
    "model_loader.py",
    "contracts.py",
    "pilot_data.py",
)


def implementation_digest():
    return fingerprint(
        {
            n: hashlib.sha256((HERE / n).read_bytes()).hexdigest()
            for n in TRAINING_MODULES
        }
    )


def assert_idle():
    path = OUTPUT / "launch.json"
    if not path.exists():
        return None
    old = json.loads(path.read_text())
    if not old.get("ended_at"):
        raise ValueError(
            "Current prepared or active job must be finished or archived explicitly first"
        )
    if old.get("pod_id") and RunPod().get(old["pod_id"]) is not None:
        raise ValueError("The previous pod is still allocated")
    return old


def export_rows(records, speaker, prefix, objects):
    selected = []
    for record in records:
        if record["speaker"]["speaker_id"] != speaker:
            continue
        if (
            record["rights"]["status"] != "approved"
            or record["review"]["training_eligible"] is not True
        ):
            raise ValueError(
                "Selected dataset contains unauthorized or ineligible audio"
            )
        selected.append(record)
    selected.sort(key=lambda r: r["clip_id"])
    rows = []
    for index, record in enumerate(selected):
        relative = object_path(record["audio"]["path"])
        if not relative.startswith("audio/"):
            raise ValueError("Audio outside export audio folder")
        blob = objects[prefix + "/" + relative]
        if blob.size > 15 * 24000 * 2 + 4096:
            raise ValueError("Clip exceeds supported audio size")
        rows.append(
            {
                "audio": f"clip-{index:06d}.wav",
                "clip_id": record["clip_id"],
                "gcs_object": blob.name,
                "generation": int(blob.generation),
                "sha256": record["audio"]["sha256"],
                "speaker_id": speaker,
                "display_number": record.get("display_number"),
                "text": record["transcript"]["verbatim_text"],
                "duration_ms": round(record["audio"]["duration_seconds"] * 1000),
                "split": "train",
                "words": record["transcript"].get("words", []),
                "delivery_spans": record.get("delivery", {}).get("reviewed_spans", []),
            }
        )
    return rows


def pack_inputs(bucket, rows, cache, destination, progress=None):
    audio_dir = cache / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)

    def fetch(row):
        path = audio_dir / row["audio"]
        if path.exists():
            check_audio(path, row)
            return
        part = path.with_suffix(".partial")
        bucket.blob(
            row["gcs_object"], generation=row["generation"]
        ).download_to_filename(
            str(part),
            if_generation_match=row["generation"],
            timeout=120,
            checksum="auto",
        )
        check_audio(part, row)
        part.replace(path)

    with ThreadPoolExecutor(max_workers=8) as pool:
        for count, future in enumerate(
            as_completed([pool.submit(fetch, r) for r in rows]), 1
        ):
            future.result()
            if progress is not None:
                progress(count,len(rows))
            if count % 100 == 0 or count == len(rows):
                print(
                    json.dumps({"verified_clips": count, "total": len(rows)}),
                    flush=True,
                )
    groups = []
    current = []
    size = 0
    for row in rows:
        count = (audio_dir / row["audio"]).stat().st_size + 1024
        if current and (size + count > 128 * 1024**2 or len(current) >= 512):
            groups.append(current)
            current = []
            size = 0
        current.append(row)
        size += count
    if current:
        groups.append(current)
    parts = []
    for index, group in enumerate(groups):
        archive = cache / f"part-{index:05d}.tar"
        with tarfile.open(archive, "w") as target:
            for row in group:
                path = audio_dir / row["audio"]
                info = tarfile.TarInfo(row["audio"])
                info.size = path.stat().st_size
                info.mode = 0o600
                with path.open("rb") as source:
                    target.addfile(info, source)
        checksum = hashlib.sha256(archive.read_bytes()).hexdigest()
        entry = verified_upload(
            bucket, archive, destination + "/" + checksum + ".tar", checksum
        )
        parts.append(
            {
                **entry,
                "size_bytes": archive.stat().st_size,
                "files": [r["audio"] for r in group],
            }
        )
    return parts


def bundle(spec):
    files = {n: (HERE / n).read_bytes() for n in MODULES}
    files["requirements.txt"] = (
        (HERE / "requirements.txt").read_bytes()
        + b"\nnumpy==1.26.4\nsoundfile==0.13.1\nhuggingface-hub==0.36.0\ngoogle-cloud-storage==3.1.0\npydub==0.25.1\n"
    )
    files["job-spec.json"] = json.dumps(
        spec, ensure_ascii=False, allow_nan=False
    ).encode()
    for name in ("cfm.py", "modules.py", "utils.py", "backbones/dit.py"):
        response = requests.get(
            f"https://raw.githubusercontent.com/AI4Bharat/IndicF5/{SOURCE_REVISION}/f5_tts/model/{name}",
            timeout=30,
        )
        response.raise_for_status()
        files["f5_tts/model/" + name] = response.content
    response = requests.get(
        f"https://raw.githubusercontent.com/AI4Bharat/IndicF5/{SOURCE_REVISION}/f5_tts/infer/utils_infer.py",
        timeout=30,
    )
    response.raise_for_status()
    if (
        hashlib.sha256(response.content).hexdigest()
        != "1d8d7874488fea18be9c72b9de81e27bd37df8522379ec5a72a3d36ab21d3dee"
    ):
        raise ValueError("Pinned official inference source checksum mismatch")
    files["official_infer.py"] = official_module(response.text)
    files["f5_tts/__init__.py"] = b""
    files["f5_tts/model/backbones/__init__.py"] = b""
    files["f5_tts/model/__init__.py"] = (
        b"from .cfm import CFM\nfrom .backbones.dit import DiT\n"
    )
    for name, content in files.items():
        if name.endswith(".py"):
            compile(content, name, "exec")
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, content in files.items():
            entry = tarfile.TarInfo(name)
            entry.size = len(content)
            entry.mode = 0o600
            archive.addfile(entry, io.BytesIO(content))
    data = buffer.getvalue()
    if len(data) > 20 * 1024**2:
        raise ValueError("Worker source bundle exceeds limit")
    return data


def publish_plan(spec, old, image):
    validate_manifest(spec["manifest"], spec["training"]["optimizer"])
    if training_binding(spec) != spec["binding"]:
        raise ValueError("Specification binding mismatch")
    data = bundle(spec)
    checksum = hashlib.sha256(data).hexdigest()
    bucket = client().bucket(BUCKET)
    prefix = spec["output_prefix"]
    blob = bucket.blob(prefix + "/worker.tar.gz")
    blob.metadata = {"sha256": checksum}
    blob.upload_from_string(data, if_generation_match=0, timeout=120, checksum="auto")
    if hashlib.sha256(blob.download_as_bytes(timeout=60)).hexdigest() != checksum:
        raise ValueError("Worker verification failed")
    spec_blob = bucket.blob(prefix + "/job-spec.json")
    spec_blob.metadata = {"sha256": fingerprint(spec)}
    spec_blob.upload_from_string(
        json.dumps(spec, ensure_ascii=False, allow_nan=False),
        content_type="application/json",
        if_generation_match=0,
        timeout=60,
    )
    if old:
        saved = OUTPUT / "attempts" / old["name"]
        saved.mkdir(parents=True, exist_ok=True)
        for name in ("launch.json", "status.json", "job-spec.json", "worker.tar.gz"):
            if (OUTPUT / name).exists():
                shutil.copy2(OUTPUT / name, saved / name)
    (OUTPUT / "worker.tar.gz").write_bytes(data)
    write(OUTPUT / "job-spec.json", spec)
    config = spec["training"]
    summary = spec["dataset_summary"]
    name = prefix.rsplit("/", 1)[1]
    plan = {
        "name": name,
        "prefix": prefix,
        "bundle_sha256": checksum,
        "image": image,
        "status": "prepared",
        "clips": summary["clips"],
        "created_at": now(),
        "training": config,
        "display_title": spec["display_title"],
        "dataset_summary": summary,
        "disk_gb": max(40, math_ceil_gb(summary["disk_required_bytes"])),
    }
    write(OUTPUT / "launch.json", plan)
    write(
        OUTPUT / "status.json",
        {
            "status": "prepared",
            "display_title": spec["display_title"],
            "training": config,
            "dataset_summary": summary,
            "provider": {},
            "step": "Verified dataset and worker ready; launch is a separate action",
        },
    )
    print(
        json.dumps(
            {
                "status": "prepared",
                "summary": summary,
                "resume_update": (spec.get("resume") or {})
                .get("receipt", {})
                .get("update", 0),
                "paid_compute_started": False,
            }
        ),
        flush=True,
    )


def math_ceil_gb(size):
    return (size + 1024**3 - 1) // 1024**3


def prepare(args):
    old = assert_idle()
    OUTPUT.mkdir(parents=True, exist_ok=True)
    code_revision = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=HERE,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    bucket_name, prefix = parse_gcs(args.package)
    if bucket_name != BUCKET:
        raise ValueError("Use the configured private voice-emotion bucket")
    cloud = client()
    bucket = cloud.bucket(bucket_name)
    manifest_blob = bucket.blob(prefix + "/manifest.jsonl")
    manifest_blob.reload(timeout=30)
    if manifest_blob.size > 100 * 1024**2:
        raise ValueError("Manifest exceeds 100 MB validation limit")
    raw = manifest_blob.download_as_bytes(
        if_generation_match=int(manifest_blob.generation), timeout=60
    )
    records = [json.loads(line) for line in raw.decode().splitlines() if line.strip()]
    objects = {b.name: b for b in bucket.list_blobs(prefix=prefix + "/audio/")}
    rows = export_rows(records, args.speaker, prefix, objects)
    config = {
        "epochs": args.epochs,
        "batch_size": args.batch_size,
        "checkpoint_every": args.checkpoint_every,
        "seed": 7934,
        "learning_rate": 1e-4,
        "warmup_updates": 30,
        "weight_decay": 0.01,
    }
    manifest = {
        "model": "ai4bharat/IndicF5",
        "revision": REVISION,
        "language": "hi-IN",
        "training_policy": "all_selected_clips",
        "samples": rows,
    }
    summary = validate_manifest(manifest, config)
    reference = next(
        (
            r
            for r in rows
            if r["clip_id"] == args.reference
            or str(r.get("display_number")) == args.reference
        ),
        None,
    )
    if not reference or reference["duration_ms"] > 10000:
        raise ValueError(
            "Select a reference clip in this speaker dataset, at most ten seconds"
        )
    texts = json.loads(args.samples.read_text())
    if (
        not isinstance(texts, list)
        or len(texts) != 3
        or any(not isinstance(t, str) or not t.strip() or len(t) > 500 for t in texts)
    ):
        raise ValueError(
            "Samples file must contain three non-empty text strings, at most 500 characters each"
        )
    dataset_id = fingerprint(manifest)
    destination = "GPU_POC/training/indicf5-pilot/datasets/prepared/" + dataset_id
    cache = OUTPUT / "training-cache" / dataset_id
    cache.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(cache).free < summary["disk_required_bytes"]:
        raise ValueError("Insufficient local disk to validate and package this dataset")
    archives = pack_inputs(bucket, rows, cache, destination)
    spec = {
        "bucket": BUCKET,
        "input_prefix": destination,
        "input_archives": archives,
        "manifest": manifest,
        "dataset_summary": summary,
        "reference_clip_id": reference["clip_id"],
        "sample_texts": texts,
        "implementation_sha256": implementation_digest(),
        "source_code_revision": code_revision,
        "image": DEFAULT_IMAGE,
        "source_package": args.package,
        "source_manifest_generation": int(manifest_blob.generation),
        "source_manifest_sha256": hashlib.sha256(raw).hexdigest(),
        "display_title": "Voice training · " + args.speaker,
        "training": {
            "mode": "finite_training",
            "optimizer": config,
            "review_each_checkpoint": False,
            "progress_timeout_seconds": 1800,
            "time_limit_removed_by_user": True,
        },
        "output_prefix": "GPU_POC/training/indicf5-pilot/emotion-indicf5-training-"
        + uuid.uuid4().hex[:10],
    }
    spec["binding"] = training_binding(spec)
    image = spec["image"]
    publish_plan(spec, old, image)


def resume(args):
    old = assert_idle()
    bucket_name, prefix = parse_gcs(args.run)
    if bucket_name != BUCKET or not prefix.startswith(
        "GPU_POC/training/indicf5-pilot/"
    ):
        raise ValueError(
            "Resume must reference a training job in the configured private bucket"
        )
    bucket = client().bucket(bucket_name)
    spec = json.loads(
        bucket.blob(prefix + "/job-spec.json").download_as_bytes(timeout=60)
    )
    if spec.get("training", {}).get("mode") != "finite_training":
        raise ValueError(
            "This resume command supports hardened finite training jobs only"
        )
    if spec["implementation_sha256"] != implementation_digest():
        raise ValueError(
            "Training code changed; use the source revision that created this run"
        )
    binding = training_binding(spec)
    if binding != spec["binding"]:
        raise ValueError("Saved specification fingerprint mismatch")
    receipt, rejected = discover(bucket, prefix, binding)
    spec["resume"] = {
        "prefix": prefix,
        "receipt": receipt,
        "skipped_invalid_updates": rejected,
    }
    spec["output_prefix"] = (
        "GPU_POC/training/indicf5-pilot/emotion-indicf5-training-"
        + uuid.uuid4().hex[:10]
    )
    publish_plan(spec, old, spec["image"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("--package", required=True)
    p.add_argument("--speaker", required=True)
    p.add_argument(
        "--reference", required=True, help="Canonical clip_id of the checked reference"
    )
    p.add_argument("--samples", type=Path, required=True)
    p.add_argument("--epochs", type=int, default=1)
    p.add_argument("--batch-size", type=int, default=4)
    p.add_argument("--checkpoint-every", type=int, default=100)
    r = sub.add_parser("resume")
    r.add_argument("--run", required=True, help="gs:// path of failed or stopped job")
    sub.add_parser(
        "discard-draft", help="Archive a prepared draft without launching compute"
    )
    p = sub.add_parser("launch")
    p.add_argument("--gpu", default="NVIDIA RTX PRO 4000 Blackwell")
    args = parser.parse_args()
    if args.action == "launch":
        launch(args.gpu)
    else:
        from control import operation_lock

        with operation_lock():
            if args.action == "prepare":
                prepare(args)
            elif args.action == "resume":
                resume(args)
            else:
                plan = json.loads((OUTPUT / "launch.json").read_text())
                if (
                    plan.get("pod_id")
                    or plan.get("attempted_at")
                    or plan["status"] not in {"prepared", "GPU unavailable"}
                ):
                    raise ValueError("Only an unlaunched draft can be discarded")
                if RunPod().find(plan["name"]):
                    raise ValueError(
                        "A matching pod exists; reconcile it before discarding"
                    )
                plan.update(status="discarded", ended_at=now())
                write(OUTPUT / "launch.json", plan)
                print("Draft archived; no compute launched")


if __name__ == "__main__":
    main()
