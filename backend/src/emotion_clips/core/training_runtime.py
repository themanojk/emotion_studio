"""Isolated process boundary for the existing audited trainer; no API process loads a model."""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any

from .errors import UserError
from .settings import get_settings

logger = logging.getLogger(__name__)


def directory(job_id: str) -> Path:
    """Resolve only an application-generated job directory."""
    if len(job_id) != 32 or any(c not in "0123456789abcdef" for c in job_id):
        raise UserError("Invalid training job")
    return get_settings().training_runtime / job_id


@lru_cache(maxsize=4)
def _local_dependencies(python: str, modified_ns: int) -> bool:
    """Probe installed packages without loading a model or downloading files."""
    try:
        result = subprocess.run(
            [
                python,
                "-c",
                "import importlib.util,sys;sys.exit(not all(importlib.util.find_spec(n) "
                "for n in ['torch','torchaudio','soundfile','safetensors','vocos',"
                "'huggingface_hub','pydub','google.cloud.storage']))",
            ],
            capture_output=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def capabilities() -> dict[str, Any]:
    """Check configured execution paths without importing or running models."""
    settings = get_settings()
    local = settings.training_local_python
    available = bool(local and local.is_file() and _local_dependencies(str(local), local.stat().st_mtime_ns))
    return {
        "local_available": available,
        "local_reason": None if available else "Configure the local inference Python environment first",
        "cloud_available": bool(settings.runpod_api_key and settings.hf_token),
        "cloud_reason": None
        if settings.runpod_api_key and settings.hf_token
        else "RunPod and Hugging Face credentials are required",
    }


def start(job_id: str, action: str, snapshot: dict[str, Any]) -> int:
    """Spawn a resumable operation without blocking API reads or cancellation."""
    settings = get_settings()
    folder = directory(job_id)
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    request = folder / "app-request.json"
    request.write_text(json.dumps(snapshot, ensure_ascii=False))
    request.chmod(0o600)
    (folder / "operation-result.json").unlink(missing_ok=True)
    environment = dict(os.environ)
    environment.update(
        EMOTION_CLIPS_PILOT_OUTPUT_DIR=str(folder),
        EMOTION_CLIPS_PILOT_ENV_FILE=str(settings.home / ".env"),
        HF_TOKEN=settings.hf_token or "",
        HF_HUB_ENABLE_HF_TRANSFER="0",
        PYTHONPATH=str(settings.home / "backend/src"),
    )
    python = (
        settings.training_local_python
        if action == "local-evaluation"
        else settings.training_python or Path(sys.executable)
    )
    if python is None:
        raise UserError("Local inference is not configured")
    with (folder / "operation.log").open("a") as log:
        process = subprocess.Popen(
            [
                str(python),
                str(settings.home / "experiments/indicf5-pilot/app_bridge.py"),
                action,
                str(folder),
            ],
            cwd=settings.home,
            env=environment,
            stdout=log,
            stderr=log,
            start_new_session=True,
        )
    return process.pid


def process_alive(pid: int, job_id: str) -> bool:
    """Check the exact job's command before trusting or signalling a saved PID."""
    try:
        ended, _ = os.waitpid(pid, os.WNOHANG)
        if ended:
            return False
    except ChildProcessError:
        pass  # A coordinator restart may adopt an operation it did not spawn.
    result = subprocess.run(
        ["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True, check=False
    )
    return (
        result.returncode == 0
        and "app_bridge.py" in result.stdout
        and str(directory(job_id)) in result.stdout
    )


def stop_process(pid: int, job_id: str) -> None:
    """Stop only a matching local inference or preparation process group."""
    import signal

    if process_alive(pid, job_id):
        os.killpg(pid, signal.SIGTERM)


def read_state(job_id: str, name: str) -> dict[str, Any]:
    """Read known private worker artifacts referenced by the database job."""
    if name not in {"app-state.json", "operation-result.json", "launch.json"}:
        raise UserError("Invalid training artifact")
    path = directory(job_id) / name
    return json.loads(path.read_text()) if path.exists() else {}
