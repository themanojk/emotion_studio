"""Verify and stage immutable cleaned inputs; prepare one pass without launching compute."""

import hashlib
import io
import json
import shutil
import tarfile
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from google.api_core.exceptions import NotFound, PreconditionFailed

from control import OUTPUT, HERE, BUCKET, client, now, write, RunPod
from prepare_inference_audit import official_module


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verified_upload(bucket, path, name, checksum):
    if sha(path) != checksum:
        raise ValueError("Local input checksum mismatch")
    blob = bucket.blob(name)
    try:
        blob.reload(timeout=30)
    except NotFound:
        blob.metadata = {"sha256": checksum}
        try:
            blob.upload_from_filename(
                str(path), if_generation_match=0, timeout=120, checksum="auto"
            )
        except PreconditionFailed:
            pass
        blob.reload(timeout=30)
    if (
        blob.size != path.stat().st_size
        or (blob.metadata or {}).get("sha256") != checksum
    ):
        raise ValueError("Existing cloud input does not match the verified derivative")
    return {"gcs_object": name, "generation": int(blob.generation), "sha256": checksum}


def validate_dataset(original, cleaned, directory):
    source = {r["audio"]: r for r in original["manifest"]["samples"]}
    rows = cleaned["samples"]
    if (
        len(rows) != 1134
        or len(source) != 1134
        or {r["audio"] for r in rows} != set(source)
    ):
        raise ValueError("Must include exactly the original 1134 Zakir clips")
    for row in rows:
        old = source[row["audio"]]
        if (
            Path(row["audio"]).name != row["audio"]
            or row["speaker_id"] != "src5-voice1"
        ):
            raise ValueError("Unexpected input path or speaker")
        for field in (
            "clip_id",
            "speaker_id",
            "text",
            "duration_ms",
            "split",
            "words",
            "delivery_spans",
        ):
            if row[field] != old[field]:
                raise ValueError("Cleaned dataset changed annotation or duration")
        if row["source_audio"]["sha256"] != old["sha256"]:
            raise ValueError("Derivative provenance mismatch")
        if sha(directory / row["audio"]) != row["sha256"]:
            raise ValueError("Derivative checksum mismatch")
    return rows


def prepare():
    old = json.loads((OUTPUT / "launch.json").read_text())
    if not old.get("ended_at") or RunPod().get(old["pod_id"]) is not None:
        raise ValueError(
            "Previous owned GPU must be released before preparing another run"
        )
    archive = OUTPUT / "attempts/emotion-indicf5-pilot-daec3c721a"
    spec = json.loads((archive / "job-spec.json").read_text())
    directory = OUTPUT / "denoised-zakir-v1/cleaned"
    cleaned = json.loads((directory / "manifest.json").read_text())
    rows = validate_dataset(spec, cleaned, directory)
    pending = json.loads((OUTPUT / "second-reference-plan.json").read_text())
    if not pending["transcript_user_verified"]:
        raise ValueError(
            "Comparison reference requires the existing user transcript verification"
        )
    raw_initial = dict(
        next(r for r in spec["manifest"]["samples"] if r["audio"] == "clip-000696.wav")
    )
    raw_evaluation = dict(pending["reference"])
    name = "emotion-indicf5-denoised-" + uuid.uuid4().hex[:10]
    prefix = "GPU_POC/training/indicf5-pilot/" + name
    dataset_sha = sha(directory / "manifest.json")
    input_prefix = (
        "GPU_POC/training/indicf5-pilot/datasets/denoised-zakir-v1/" + dataset_sha
    )
    bucket = client().bucket(BUCKET)
    print(
        json.dumps({"status": "uploading_verified_cleaned_inputs", "total": len(rows)}),
        flush=True,
    )

    def upload(row):
        return {
            **row,
            **verified_upload(
                bucket,
                directory / row["audio"],
                input_prefix + "/audio/" + row["audio"],
                row["sha256"],
            ),
        }

    uploaded = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        for count, future in enumerate(
            as_completed([pool.submit(upload, row) for row in rows]), 1
        ):
            row = future.result()
            uploaded[row["audio"]] = row
            if count % 100 == 0 or count == len(rows):
                print(json.dumps({"uploaded": count, "total": len(rows)}), flush=True)
    for label, row in [("initial", raw_initial), ("evaluation", raw_evaluation)]:
        source = OUTPUT / "denoised-zakir-v1/originals" / row["audio"]
        row.update(
            verified_upload(
                bucket,
                source,
                input_prefix + "/references/" + label + ".wav",
                row["sha256"],
            )
        )
        row["audio"] = "reference-" + label + ".wav"
    original_config = dict(spec["training"])
    spec["training"].update(
        mode="denoised_comparison", passes=1, review_each_checkpoint=False
    )
    spec.update(
        input_prefix=input_prefix,
        output_prefix=prefix,
        display_title="Zakir voice · cleaned-data training comparison",
        initialization_reference=raw_initial,
        evaluation_reference=raw_evaluation,
        evaluation_texts=pending["sample_texts"] + [raw_evaluation["text"]],
        comparison=pending["comparison"],
    )
    spec["manifest"] = {
        **cleaned,
        "samples": [uploaded[r["audio"]] for r in rows],
        "storage": "gcs",
        "audio_root": input_prefix + "/audio",
        "listening_review": "one_reference_accepted_by_user; remaining clips not individually reviewed",
    }
    spec["experiment"] = {
        "source_manifest_sha256": dataset_sha,
        "original_training_config": original_config,
        "source_training_job": pending["comparison"]["source_training_job"],
        "changed_variable": "training audio cleanup",
        "initialization": "Replay original three baseline generations before adapter initialization; original initial tensors unavailable",
        "held_out_evaluation": False,
        "expected_updates": 284,
        "expected_checkpoints": [96, 192, 284],
    }
    data = (OUTPUT / "worker.tar.gz").read_bytes()
    if hashlib.sha256(data).hexdigest() != old["bundle_sha256"]:
        raise ValueError("Previous pinned source bundle checksum mismatch")
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as source:
        files = {
            m.name: source.extractfile(m).read()
            for m in source.getmembers()
            if m.isfile()
        }
    for filename in (
        "cloud_runtime.py",
        "iterative.py",
        "denoised_training.py",
        "inference_audit_run.py",
        "runner.py",
        "trainer.py",
    ):
        files[filename] = (HERE / filename).read_bytes()
    official_source = (OUTPUT / "official-inference-audit/utils_infer.py").read_bytes()
    if (
        hashlib.sha256(official_source).hexdigest()
        != pending["comparison"]["source_provenance"]["utils_infer_sha256"]
    ):
        raise ValueError("Official inference source checksum mismatch")
    files["official_infer.py"] = official_module(official_source.decode())
    files["job-spec.json"] = json.dumps(spec, ensure_ascii=False).encode()
    if b"pydub==" not in files["requirements.txt"]:
        files["requirements.txt"] += b"\npydub==0.25.1\n"
    for filename, content in files.items():
        if filename.endswith(".py"):
            compile(content, filename, "exec")
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as target:
        for filename, content in files.items():
            info = tarfile.TarInfo(filename)
            info.size = len(content)
            info.mode = 0o600
            target.addfile(info, io.BytesIO(content))
    bundle = buffer.getvalue()
    if len(bundle) > 20 * 1024 * 1024:
        raise ValueError("Worker bundle exceeds limit")
    checksum = hashlib.sha256(bundle).hexdigest()
    blob = bucket.blob(prefix + "/worker.tar.gz")
    blob.metadata = {"sha256": checksum}
    blob.upload_from_string(bundle, if_generation_match=0, timeout=120, checksum="auto")
    if hashlib.sha256(blob.download_as_bytes(timeout=60)).hexdigest() != checksum:
        raise ValueError("Published bundle checksum mismatch")
    ref_path = "references/verified-reference.wav"
    bucket.copy_blob(
        bucket.blob(
            raw_evaluation["gcs_object"], generation=raw_evaluation["generation"]
        ),
        bucket,
        new_name=prefix + "/" + ref_path,
        if_generation_match=0,
        if_source_generation_match=raw_evaluation["generation"],
    )
    record = {
        "path": ref_path,
        "sha256": raw_evaluation["sha256"],
        "duration_seconds": raw_evaluation["duration_ms"] / 1000,
        "synthetic": False,
        "is_reference": True,
        "phase": "verified-reference",
        "speaker_id": "src5-voice1",
        "sample": 0,
        "text": raw_evaluation["text"],
        "transcript_user_verified": True,
    }
    bucket.blob(prefix + "/generation-comparison.json").upload_from_string(
        json.dumps(
            {
                "status": "completed",
                "step": "Same raw reference used for both trained checkpoints",
                "samples": [record],
            }
        ),
        if_generation_match=0,
        content_type="application/json",
    )
    preserved = OUTPUT / "attempts" / old["name"]
    preserved.mkdir(parents=True, exist_ok=True)
    for filename in ("launch.json", "status.json", "job-spec.json", "worker.tar.gz"):
        shutil.copy2(OUTPUT / filename, preserved / filename)
    (OUTPUT / "worker.tar.gz").write_bytes(bundle)
    write(OUTPUT / "job-spec.json", spec)
    write(
        OUTPUT / "launch.json",
        {
            "name": name,
            "prefix": prefix,
            "bundle_sha256": checksum,
            "image": old["image"],
            "status": "prepared",
            "clips": len(rows),
            "created_at": now(),
            "training": spec["training"],
            "display_title": spec["display_title"],
            "source_training_job": spec["experiment"]["source_training_job"],
        },
    )
    write(
        OUTPUT / "status.json",
        {
            "status": "prepared",
            "display_title": spec["display_title"],
            "training": spec["training"],
            "provider": {},
            "step": "Cleaned dataset and worker verified; GPU not started",
        },
    )
    print(
        json.dumps(
            {
                "status": "prepared",
                "clips": len(rows),
                "updates": 284,
                "checkpoints": 3,
                "matched_samples": 8,
            }
        ),
        flush=True,
    )


if __name__ == "__main__":
    prepare()
