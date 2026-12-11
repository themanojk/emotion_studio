"""Create a resumable local derivative dataset; never change cloud sources or start compute."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time

import numpy as np
import soundfile as sf

FILTER = "afftdn=nr=10:nf=-40:tn=1:gs=8"
RECIPE = {
    "version": 1,
    "filter": FILTER,
    "level_match": "original_rms",
    "peak_limit": 0.98,
    "sample_rate": 24000,
    "channels": 1,
    "subtype": "PCM_16",
}


def digest(path):
    value = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n")
    os.chmod(temp, 0o600)
    temp.replace(path)


def checked_audio(path):
    info = sf.info(path)
    if info.samplerate != 24000 or info.channels != 1 or info.subtype != "PCM_16":
        raise ValueError("Source must be 24 kHz mono PCM16")
    audio, rate = sf.read(path, dtype="float64")
    if not len(audio) or not np.isfinite(audio).all() or np.mean(audio**2) <= 1e-12:
        raise ValueError("Audio is empty, silent, or non-finite")
    return audio, rate


def clean_clip(source, destination, expected_sha256, ffmpeg="ffmpeg"):
    """Keep frame count and rate, match RMS subject to peak headroom, preserve source bytes."""
    source, destination = Path(source), Path(destination)
    if source.resolve() == destination.resolve() or destination.exists():
        raise ValueError("Refusing to overwrite source or an existing output")
    if digest(source) != expected_sha256:
        raise ValueError("Source checksum mismatch")
    original, rate = checked_audio(source)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".denoise-", dir=destination.parent) as folder:
        filtered = Path(folder) / "filtered.wav"
        result = subprocess.run(
            [
                ffmpeg,
                "-nostdin",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                str(source),
                "-af",
                FILTER,
                "-threads",
                "1",
                "-c:a",
                "pcm_f32le",
                str(filtered),
            ],
            capture_output=True,
            timeout=90,
        )
        if result.returncode:
            raise ValueError("FFmpeg cleanup failed")
        audio, filtered_rate = sf.read(filtered, dtype="float64")
        if filtered_rate != rate or audio.shape != original.shape or not np.isfinite(audio).all():
            raise ValueError("Cleanup changed the audio shape, rate, or produced invalid samples")
        rms_before = float(np.sqrt(np.mean(original**2)))
        rms_filtered = float(np.sqrt(np.mean(audio**2)))
        peak_filtered = float(np.max(np.abs(audio)))
        if rms_filtered <= 1e-6 or peak_filtered <= 1e-6:
            raise ValueError("Cleanup removed the audio")
        gain = min(rms_before / rms_filtered, RECIPE["peak_limit"] / peak_filtered)
        candidate = Path(folder) / "cleaned.wav"
        sf.write(candidate, audio * gain, rate, subtype="PCM_16")
        output, _ = checked_audio(candidate)
        if len(output) != len(original) or digest(source) != expected_sha256:
            raise ValueError("Source or alignment changed during cleanup")
        peak = float(np.max(np.abs(output)))
        rms_after = float(np.sqrt(np.mean(output**2)))
        if peak > 0.981:
            raise ValueError("Output exceeds peak headroom")
        os.chmod(candidate, 0o600)
        # Exclusive publication: an existing derivative is never silently replaced.
        os.link(candidate, destination)
    return {
        "source_sha256": expected_sha256,
        "output_sha256": digest(destination),
        "frames": len(original),
        "sample_rate": rate,
        "duration_seconds": len(original) / rate,
        "recipe": RECIPE,
        "gain": gain,
        "source_rms_dbfs": 20 * math.log10(rms_before),
        "output_rms_dbfs": 20 * math.log10(rms_after),
        "peak": peak,
        "level_change_db": 20 * math.log10(rms_after / rms_before),
        "source_clipped_samples": int(np.count_nonzero(np.abs(original) >= 0.9999)),
        "alignment_preserved": True,
        "listening_review": "pending",
    }


def validate_rows(spec, speaker):
    rows = [dict(row) for row in spec["manifest"]["samples"] if row["speaker_id"] == speaker]
    if not rows:
        raise ValueError("No clips for selected speaker")
    names = set()
    for row in rows:
        name = row["audio"]
        sha = row["sha256"]
        if Path(name).name != name or "\\" in name or not name.endswith(".wav") or name in names:
            raise ValueError("Unsafe or duplicate clip name")
        if len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha):
            raise ValueError("Invalid source checksum")
        if not row["gcs_object"].startswith(spec["input_prefix"] + "/audio/") or row["generation"] <= 0:
            raise ValueError("Source outside the approved export")
        names.add(name)
    return rows


def run(spec_path, output, speaker, workers=4, ffmpeg="ffmpeg"):
    """Download authenticated sources and process locally with bounded CPU concurrency."""
    from google.cloud import storage
    from google.api_core.retry import Retry

    output = Path(output)
    spec = json.loads(Path(spec_path).read_text())
    rows = validate_rows(spec, speaker)
    ffmpeg = shutil.which(ffmpeg)
    if not ffmpeg:
        raise ValueError("FFmpeg is required")
    version = subprocess.check_output([ffmpeg, "-version"], text=True).splitlines()[0]
    output.mkdir(parents=True, exist_ok=True)
    estimated = sum(row["duration_ms"] for row in rows) * 24 * 2 * 2
    if shutil.disk_usage(output).free < estimated + 1024**3:
        raise ValueError("Insufficient space for originals, derivatives, and working files")
    binding = {
        "speaker_id": speaker,
        "bucket": spec["bucket"],
        "recipe": RECIPE,
        "ffmpeg_version": version,
        "source_manifest_sha256": digest(spec_path),
        "clips": len(rows),
    }
    binding_path = output / "dataset-binding.json"
    if binding_path.exists() and json.loads(binding_path.read_text()) != binding:
        raise ValueError("Output directory belongs to a different source, recipe, or FFmpeg version")
    if not binding_path.exists():
        write_json(binding_path, binding)
    lock_path = output / ".running.lock"
    try:
        lock = os.open(lock_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise ValueError(
            "Dataset cleanup is already locked; check the prior process before retrying"
        ) from None
    os.write(lock, str(os.getpid()).encode())
    os.close(lock)
    started = time.monotonic()
    total_ms = sum(row["duration_ms"] for row in rows)
    local = threading.local()
    results = {}
    errors = []
    completed_ms = 0
    state = {
        "status": "running",
        "step": "Downloading and cleaning clips",
        "completed": 0,
        "total": len(rows),
        "workers": workers,
        "audio_total_ms": total_ms,
        "failed": 0,
    }

    def report():
        state.update(
            elapsed_seconds=round(time.monotonic() - started, 1),
            audio_completed_ms=completed_ms,
            percent=round(100 * len(results) / len(rows), 1),
        )
        write_json(output / "progress.json", state)
        print(json.dumps(state), flush=True)

    def process(row):
        source = output / "originals" / row["audio"]
        dest = output / "cleaned" / row["audio"]
        receipt_path = output / "receipts" / (row["audio"] + ".json")
        if dest.exists():
            if not receipt_path.exists():
                raise ValueError("Existing derivative has no receipt; manual reconciliation required")
            receipt = json.loads(receipt_path.read_text())
            if (
                receipt["source_sha256"] != row["sha256"]
                or receipt["recipe"] != RECIPE
                or digest(dest) != receipt["output_sha256"]
                or not source.exists()
                or digest(source) != row["sha256"]
            ):
                raise ValueError("Existing files fail resume verification")
            return row, receipt, True
        source.parent.mkdir(parents=True, exist_ok=True)
        if not source.exists():
            if not hasattr(local, "client"):
                local.client = storage.Client()
            temporary = source.with_suffix(".download")
            try:
                blob = local.client.bucket(spec["bucket"]).blob(
                    row["gcs_object"], generation=row["generation"]
                )
                blob.download_to_filename(
                    str(temporary),
                    if_generation_match=row["generation"],
                    timeout=60,
                    retry=Retry(deadline=120),
                    checksum="auto",
                )
                if digest(temporary) != row["sha256"]:
                    raise ValueError("Downloaded source checksum mismatch")
                os.chmod(temporary, 0o600)
                os.link(temporary, source)
            finally:
                temporary.unlink(missing_ok=True)
        receipt = clean_clip(source, dest, row["sha256"], ffmpeg)
        receipt.update(
            source_uri=f"gs://{spec['bucket']}/{row['gcs_object']}",
            source_generation=row["generation"],
            clip_id=row["clip_id"],
            ffmpeg_version=version,
        )
        write_json(receipt_path, receipt)
        return row, receipt, False

    try:
        report()
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(process, row): row for row in rows}
            for future in as_completed(futures):
                row = futures[future]
                try:
                    _, receipt, reused = future.result()
                    results[row["audio"]] = receipt
                    completed_ms += row["duration_ms"]
                    state["reused"] = state.get("reused", 0) + int(reused)
                except Exception as exc:
                    errors.append({"audio": row["audio"], "error_type": type(exc).__name__})
                state.update(completed=len(results), failed=len(errors))
                if (len(results) + len(errors)) % 10 == 0 or len(results) + len(errors) == len(rows):
                    report()
        write_json(output / "errors.json", errors)
        if errors:
            state.update(
                status="failed", step="Some clips failed verification; no training manifest published"
            )
            report()
            raise RuntimeError(f"{len(errors)} clips failed; inspect local errors and retry")
        cleaned_rows = []
        for row in rows:
            receipt = results[row["audio"]]
            cleaned = {k: v for k, v in row.items() if k not in {"gcs_object", "generation", "sha256"}}
            cleaned.update(
                sha256=receipt["output_sha256"],
                source_audio={
                    "uri": receipt["source_uri"],
                    "generation": row["generation"],
                    "sha256": row["sha256"],
                },
            )
            cleaned_rows.append(cleaned)
        manifest = {
            **spec["manifest"],
            "samples": cleaned_rows,
            "preprocessing": binding,
            "storage": "local",
            "audio_root": ".",
            "listening_review": "pending",
        }
        write_json(output / "cleaned" / "manifest.json", manifest)
        write_json(
            output / "summary.json",
            {
                **binding,
                "duration_minutes": total_ms / 60000,
                "completed": len(results),
                "failed": 0,
                "elapsed_seconds": time.monotonic() - started,
                "level_change_over_1db": sum(abs(r["level_change_db"]) > 1 for r in results.values()),
                "frames_preserved": True,
                "originals_preserved": True,
                "listening_review": "pending",
            },
        )
        state.update(status="completed", step="Cleaned dataset verified and saved locally")
        report()
    except BaseException:
        if state["status"] == "running":
            state.update(status="failed", step="Cleanup interrupted; verified clips can be reused")
            report()
        raise
    finally:
        lock_path.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--speaker", required=True)
    parser.add_argument("--workers", type=int, choices=range(1, 9), default=4)
    parser.add_argument("--ffmpeg", default="ffmpeg")
    args = parser.parse_args()
    run(args.spec, args.output, args.speaker, args.workers, args.ffmpeg)
