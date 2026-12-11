"""One cleaned-data pass, followed by matched raw/clean-trained checkpoint samples."""

import random
from pathlib import Path

import numpy as np
import soundfile as sf
import torch
from safetensors import safe_open

from inference_audit_run import playback_audio
from iterative import run_iterative
from runner import digest, write_json
from trainer import BASE_SEED, restore


def fetch_reference(cloud, row):
    path = cloud.root / "data" / row["audio"]
    if path.parent != cloud.root / "data" or not row["audio"].startswith("reference-"):
        raise ValueError("Reference must be separate from training clips")
    if not row["gcs_object"].startswith(cloud.spec["input_prefix"] + "/references/"):
        raise ValueError("Reference outside approved input folder")
    cloud.bucket.blob(
        row["gcs_object"], generation=int(row["generation"])
    ).download_to_filename(
        str(path),
        if_generation_match=int(row["generation"]),
        timeout=120,
        checksum="auto",
    )
    if digest(path) != row["sha256"]:
        raise ValueError("Reference checksum mismatch")


def compare(cloud, model, parameters, metadata, checkpoint):
    from official_infer import preprocess_ref_audio_text, infer_process

    reference = cloud.spec["evaluation_reference"]
    source = cloud.root / "raw-trained-source.safetensors"
    comparison = cloud.spec["comparison"]
    cloud.bucket.blob(comparison["checkpoint_object"]).download_to_filename(
        str(source), timeout=120
    )
    if digest(source) != comparison["checkpoint_sha256"]:
        raise ValueError("Original checkpoint checksum mismatch")
    with safe_open(source, framework="pt") as handle:
        original_metadata = handle.metadata()
    prepared_path, prepared_text = preprocess_ref_audio_text(
        str(cloud.root / "data" / reference["audio"]),
        reference["text"],
        show_info=lambda *_: None,
        device="cuda",
    )
    records = []
    texts = cloud.spec["evaluation_texts"]
    cleaned_sha = digest(checkpoint)
    try:
        for phase, selected, expected in [
            ("raw-trained-284", source, original_metadata),
            ("cleaned-trained-284", checkpoint, metadata),
        ]:
            if restore(selected, parameters, expected) != 284:
                raise ValueError("Comparison requires first-pass checkpoint 284")
            model.cfm.eval()
            model.vocoder.eval()
            for index, text in enumerate(texts, 1):
                cloud.progress(
                    "Generating " + phase + " comparison samples",
                    completed=len(records),
                    total=2 * len(texts),
                    optimizer_updates=284,
                    checkpoint_count=3,
                )
                random.seed(BASE_SEED + index)
                torch.manual_seed(BASE_SEED + index)
                with torch.inference_mode():
                    audio, rate, _ = infer_process(
                        prepared_path,
                        prepared_text,
                        text,
                        model.cfm,
                        model.vocoder,
                        nfe_step=32,
                        cfg_strength=2.0,
                        sway_sampling_coef=-1.0,
                        speed=1.0,
                        fix_duration=None,
                        device="cuda",
                        show_info=lambda *_: None,
                    )
                raw = np.asarray(audio, dtype=np.float32)
                if (
                    rate != 24000
                    or raw.ndim != 1
                    or not np.isfinite(raw).all()
                    or not 1 <= len(raw) / rate <= 30
                ):
                    raise ValueError("Invalid comparison audio")
                audio = playback_audio(raw, official=True)
                # The fourth item reproduces the verified 9.73-second reference sentence.
                if index <= 3 and len(audio) < 10 * rate:
                    raise ValueError(
                        "Requested comparison sample is shorter than ten seconds"
                    )
                destination = cloud.root / "samples" / phase / f"sample-{index}.wav"
                raw_path = cloud.root / "raw-samples" / phase / destination.name
                destination.parent.mkdir(parents=True, exist_ok=True)
                raw_path.parent.mkdir(parents=True, exist_ok=True)
                sf.write(destination, audio, rate, subtype="PCM_16")
                sf.write(raw_path, raw, rate, subtype="FLOAT")
                record = dict(
                    phase=phase,
                    display_label=(
                        "Original-data training"
                        if phase.startswith("raw-")
                        else "Cleaned-data training"
                    ),
                    speaker_id="src5-voice1",
                    sample=index,
                    path=str(destination.relative_to(cloud.root)),
                    raw_path=str(raw_path.relative_to(cloud.root)),
                    sha256=digest(destination),
                    raw_sha256=digest(raw_path),
                    checkpoint_sha256=digest(selected),
                    reference_sha256=reference["sha256"],
                    reference_cleaned=False,
                    text=text,
                    seed=BASE_SEED + index,
                    duration_seconds=len(audio) / rate,
                    synthetic=True,
                    sampling_steps=32,
                    inference_path="official",
                    timing="natural",
                    requested_style="neutral",
                    delivery_control_applied=False,
                    listening_review="pending",
                    minimum_ten_seconds_met=len(audio) >= rate * 10,
                    playback_loudness_dbfs=-20,
                )
                write_json(destination.with_suffix(".json"), record)
                for path in (raw_path, destination, destination.with_suffix(".json")):
                    cloud.publish(path)
                records.append(record)
        if (
            digest(checkpoint) != cleaned_sha
            or digest(source) != comparison["checkpoint_sha256"]
        ):
            raise ValueError("A comparison checkpoint changed")
        return records
    finally:
        Path(prepared_path).unlink(missing_ok=True)


def run(cloud):
    def prepare():
        cloud.prepare_data()
        for key in ("initialization_reference", "evaluation_reference"):
            fetch_reference(cloud, cloud.spec[key])

    return run_iterative(
        cloud.root,
        cloud.spec,
        cloud.progress,
        cloud.publish,
        prepare,
        lambda *_: (_ for _ in ()).throw(ValueError("No billable review wait allowed")),
        finish=lambda model, parameters, metadata, checkpoint: compare(
            cloud, model, parameters, metadata, checkpoint
        ),
    )
