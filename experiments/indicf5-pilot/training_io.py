"""Validated audio staging and bounded archive downloads before training."""

import json
import math
import shutil
import tarfile
import wave
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from checkpoint_store import digest
from training_contract import object_path


def check_audio(path, row):
    if digest(path) != row["sha256"]:
        raise ValueError("Training audio checksum mismatch")
    with wave.open(str(path), "rb") as audio:
        if (
            audio.getnchannels(),
            audio.getsampwidth(),
            audio.getframerate(),
            audio.getcomptype(),
        ) != (1, 2, 24000, "NONE"):
            raise ValueError("Expected mono 24 kHz PCM16 WAV")
        frames = audio.getnframes()
        data = audio.readframes(frames)
        if len(data) != frames * 2 or abs(frames / 24 - row["duration_ms"]) > 2:
            raise ValueError("Audio duration or frame count mismatch")
        import numpy as np

        values = np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768
        if not len(values) or np.sqrt(np.mean(values**2)) < 0.003:
            raise ValueError(
                "Training audio is silent or below the existing training threshold"
            )


def unpack(archive, directory, rows):
    expected = {r["audio"]: r for r in rows}
    seen = set()
    with tarfile.open(archive, "r:") as stream:
        for member in stream:
            if (
                not member.isfile()
                or member.name not in expected
                or member.name in seen
                or Path(member.name).name != member.name
            ):
                raise ValueError("Unexpected or unsafe audio archive member")
            if (
                member.size
                > math.ceil(expected[member.name]["duration_ms"] * 48) + 4096
            ):
                raise ValueError("Audio archive member exceeds declared size")
            with (
                stream.extractfile(member) as source,
                (directory / member.name).open("xb") as target,
            ):
                shutil.copyfileobj(source, target, 1024 * 1024)
            check_audio(directory / member.name, expected[member.name])
            seen.add(member.name)
    if seen != set(expected):
        raise ValueError("Audio archive is missing approved clips")


def prepare_archives(cloud):
    spec = cloud.spec
    rows = spec["manifest"]["samples"]
    parts = spec["input_archives"]
    inventory = [name for part in parts for name in part["files"]]
    if len(inventory) != len(set(inventory)) or set(inventory) != {
        r["audio"] for r in rows
    }:
        raise ValueError("Archive inventory differs from dataset")
    directory = cloud.root / "data"
    directory.mkdir(exist_ok=True)
    archive_dir = cloud.root / "input-archives"
    archive_dir.mkdir(exist_ok=True)
    required = spec["dataset_summary"]["disk_required_bytes"]
    if shutil.disk_usage(cloud.root).free < required:
        raise ValueError("Insufficient disk for staged training data and models")
    by_name = {r["audio"]: r for r in rows}

    def fetch(index, part):
        source = object_path(part["gcs_object"])
        if not source.startswith(spec["input_prefix"] + "/"):
            raise ValueError("Archive outside approved dataset")
        path = archive_dir / f"part-{index:05d}.tar"
        blob = cloud.bucket.blob(source, generation=part["generation"])
        blob.reload(timeout=30)
        if blob.size != part["size_bytes"] or blob.size > 130 * 1024**2:
            raise ValueError(
                "Prepared archive size is inconsistent or exceeds its limit"
            )
        blob.download_to_filename(
            str(path),
            if_generation_match=part["generation"],
            timeout=300,
            checksum="auto",
        )
        if digest(path) != part["sha256"]:
            raise ValueError("Archive checksum mismatch")
        unpack(path, directory, [by_name[n] for n in part["files"]])
        path.unlink()
        return len(part["files"])

    cloud.progress(
        "Downloading and verifying prepared audio archives",
        completed=0,
        total=len(rows),
    )
    completed = 0
    with ThreadPoolExecutor(max_workers=2) as pool:
        for future in as_completed(
            [pool.submit(fetch, i, p) for i, p in enumerate(parts)]
        ):
            completed += future.result()
            cloud.progress(
                "Downloading and verifying prepared audio archives",
                completed=completed,
                total=len(rows),
            )
    (directory / "manifest.json").write_text(
        json.dumps(spec["manifest"], ensure_ascii=False, allow_nan=False)
    )
    (cloud.root / "sample-prompts.json").write_text(
        json.dumps(spec["sample_texts"], ensure_ascii=False)
    )
