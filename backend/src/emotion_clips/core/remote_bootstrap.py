"""Direct installation on an official public image; no private registry is required."""

from __future__ import annotations

import hashlib
import io
import tarfile
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from .media import signed_url
from .remote_contract import Artifact
from .remote_storage import RemoteStorage
from .settings import get_settings

# This pre-install entry point only has the standard library. Values arrive through environment
# variables, never interpolated into shell source. The archive is hash checked before extraction.
BOOTSTRAP = (
    Path(__file__).with_name("remote_progress.py").read_text()
    + r"""
import hashlib, io, json, os, pathlib, subprocess, tarfile, urllib.request
progress = Timeline()
stop_heartbeat = threading.Event()
def publish():
    try:
        request = urllib.request.Request(os.environ["EMOTION_PROGRESS_URL"],
            data=json.dumps(progress.snapshot()).encode(), method="PUT",
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=10): pass
    except Exception:
        print("Bootstrap progress upload unavailable", flush=True)
def step(name):
    progress.update(name)
    publish()
def heartbeat():
    while not stop_heartbeat.wait(10): publish()
thread = threading.Thread(target=heartbeat, daemon=True)
thread.start()
try:
    step("Installing system dependencies")
    subprocess.run(["apt-get", "update", "-qq"], check=True)
    subprocess.run(["apt-get", "install", "-y", "--no-install-recommends",
                    "ffmpeg", "libsndfile1", "libgomp1"], check=True)
    step("Installing package manager")
    subprocess.run(["python", "-m", "pip", "install", "--no-cache-dir", "uv==0.9.17"], check=True)
    step("Downloading verified worker")
    with urllib.request.urlopen(os.environ["EMOTION_BUNDLE_URL"], timeout=120) as response:
        data = response.read(20 * 1024 * 1024 + 1)
    if hashlib.sha256(data).hexdigest() != os.environ["EMOTION_BUNDLE_SHA256"]:
        raise RuntimeError("Worker archive verification failed")
    root = pathlib.Path("/app")
    root.mkdir(exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        archive.extractall(root, filter="data")
    os.chdir(root / "backend")
    step("Installing Python dependencies")
    extras = os.environ.get("EMOTION_EXTRAS") or (
        "remote-gpu" if os.environ["EMOTION_STAGE"] == "gpu" else "remote-cpu"
    )
    # only the packages its work needs: not the default groups (dev tools, the local model set)
    flags = [f for extra in extras.split(",") for f in ("--extra", extra)]
    subprocess.run(["uv", "sync", "--frozen", "--no-default-groups", *flags], check=True)
    progress.finish("completed")
    stop_heartbeat.set()
    thread.join(timeout=12)
    publish()
except Exception:
    progress.finish("failed")
    progress.details["failed"] = True
    stop_heartbeat.set()
    thread.join(timeout=12)
    publish()
    raise
command = [str(root / "backend/.venv/bin/python"), "-m", "emotion_clips.worker.remote"]
os.execv(command[0], command + json.loads(os.environ["EMOTION_STAGE_ARGS"]))
"""
)


def bundle_worker(root: Path, store: RemoteStorage) -> Artifact:
    """Publish only source/config/locked dependency files, never local secrets or recordings."""
    names = [root / "backend/pyproject.toml", root / "backend/uv.lock"]
    names += sorted((root / "backend/src").rglob("*.py"))
    names += sorted((root / "config").rglob("*.yaml"))
    names += sorted((root / "config").rglob("*.json"))
    names += sorted((root / "config").rglob("*.txt"))
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for path in names:
            if path.is_symlink():
                raise ValueError("Source bundle cannot contain symlinks")
            archive.add(path, arcname=str(path.relative_to(root)), recursive=False)
    data = buffer.getvalue()
    if len(data) > 20 * 1024 * 1024:
        raise ValueError("Worker source bundle exceeds 20 MB")
    digest = hashlib.sha256(data).hexdigest()
    settings = get_settings()
    uri = f"gs://{settings.gcs_bucket}/{settings.remote_output_prefix}/bootstrap/{digest}.tar.gz"
    with TemporaryDirectory() as directory:
        path = Path(directory) / "worker.tar.gz"
        path.write_bytes(data)
        return store.put_file(uri, path, "application/gzip")


def bootstrap_payload(
    command: list[str], stage: str, progress_uri: str, extras: list[str] | None = None
) -> dict[str, Any]:
    """`extras`: the worker's optional packages to install (by default the stage's own).
    Use secret references and a short-lived signed source-code URL, never embed key material."""
    import json

    settings = get_settings()
    if not settings.runpod_bundle_uri or not settings.runpod_bundle_sha256:
        raise ValueError("Prepare and verify a worker bundle before launching")
    return {
        "image": settings.runpod_base_image,
        "entrypoint": ["python", "-c", BOOTSTRAP],
        "cmd": [],
        "disk": 50,
        "env": {
            "EMOTION_BUNDLE_URL": signed_url(settings.runpod_bundle_uri),
            "EMOTION_PROGRESS_URL": RemoteStorage().progress_url(progress_uri),
            "EMOTION_BUNDLE_SHA256": settings.runpod_bundle_sha256,
            "EMOTION_STAGE": stage,
            **({"EMOTION_EXTRAS": ",".join(extras)} if extras else {}),
            "EMOTION_STAGE_ARGS": json.dumps(command[3:]),
            "EMOTION_CLIPS_HOME": "/app",
            "EMOTION_CLIPS_DATA_DIR": "/workspace/data",
            "EMOTION_CLIPS_REMOTE_ADC_JSON": "{{ RUNPOD_SECRET_"
            + str(settings.runpod_gcs_secret_name)
            + " }}",
            **(
                {"HF_TOKEN": "{{ RUNPOD_SECRET_" + str(settings.runpod_hf_secret_name) + " }}"}
                if stage == "gpu" or "remote-gpu" in (extras or [])
                else {}
            ),
        },
    }
