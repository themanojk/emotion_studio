"""Reconcile database-owned operations without blocking live progress or cancellation."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core import training_runtime as runtime
from ..core.settings import get_settings
from ..db.models import VoiceCheckpoint, VoiceTrainingJob
from .training import TERMINAL

logger = logging.getLogger(__name__)


def _launch(s: Session, job: VoiceTrainingJob, operation: str) -> None:
    request = {**job.spec, "job_id": job.id, "gpu_type": get_settings().training_gpu_type}
    pid = runtime.start(job.id, operation, request)
    job.state = {
        **job.state,
        "operation": {"pid": pid, "action": operation, "started_at": datetime.now(UTC).isoformat()},
    }
    s.flush()


def _save_snapshot(s: Session, job: VoiceTrainingJob, value: dict[str, Any]) -> None:
    if not value:
        return
    operation = job.state.get("operation")
    job.state = {
        **job.state,
        **{k: v for k, v in value.items() if k not in {"worker", "receipts", "plan"}},
        "operation": operation,
    }
    job.progress = value.get("worker") or value.get("bootstrap") or job.progress
    prefix = value.get("output_uri")
    if prefix:
        existing = set(s.scalars(select(VoiceCheckpoint.update).where(VoiceCheckpoint.job_id == job.id)))
        for receipt in value.get("receipts", []):
            if receipt["update"] in existing or not receipt.get("verified"):
                continue
            s.add(
                VoiceCheckpoint(
                    id=uuid.uuid4().hex,
                    job_id=job.id,
                    update=receipt["update"],
                    adapter_uri=prefix + "/" + receipt["adapter"]["path"],
                    adapter_sha256=receipt["adapter"]["sha256"],
                    optimizer_uri=prefix + "/" + receipt["optimizer"]["path"],
                    receipt=receipt,
                )
            )
            existing.add(receipt["update"])
    if value.get("status") in TERMINAL:
        job.status = value["status"]
        job.error = value.get("error")
        if job.status == "failed" and not job.error:
            job.error = "Worker failed; verified checkpoints remain available"


def reconcile(s: Session, job: VoiceTrainingJob) -> None:
    """Advance one job, preserving explicit paid start and immutable checkpoints."""
    cancelling = job.status == "cancelling"
    operation = job.state.get("operation")
    if operation:
        _save_snapshot(s, job, runtime.read_state(job.id, "app-state.json"))
        alive = runtime.process_alive(operation["pid"], job.id)
        if job.status == "cancelling" and operation["action"] in {"prepare", "local-evaluation"}:
            runtime.stop_process(operation["pid"], job.id)
            if runtime.process_alive(operation["pid"], job.id):
                return
            job.status = "cancelled"
            job.state = {**job.state, "operation": None}
            return
        if alive:
            age = (datetime.now(UTC) - datetime.fromisoformat(operation["started_at"])).total_seconds()
            if age > get_settings().training_prepare_timeout_seconds and operation["action"] in {
                "prepare",
                "local-evaluation",
            }:
                runtime.stop_process(operation["pid"], job.id)
                job.error = "Local operation exceeded its time limit and is stopping"
                job.status = "cancelling"
            return
        result = runtime.read_state(job.id, "operation-result.json")
        job.state = {**job.state, "operation": None}
        if not result.get("ok"):
            # An uncertain cloud launch must be reconciled, never blindly recreated.
            plan = runtime.read_state(job.id, "launch.json")
            if operation["action"] == "launch" and plan.get("attempted_at"):
                job.status = "running"
                job.error = "Reconciling allocation response"
                return
            if operation["action"] == "sync":
                job.error = "Progress temporarily unavailable; allocation is being reconciled"
                return
            job.status = "failed"
            job.error = result.get(
                "error", "Operation exited unexpectedly; prepare recovery from a saved checkpoint"
            )
            return
        job.error = None
        if operation["action"] == "prepare":
            job.status = "evaluation_launch_requested" if job.kind == "evaluation" else "ready"
        elif operation["action"] == "launch":
            job.status = "running"
        elif operation["action"] == "local-evaluation":
            job.status = "completed"
        elif operation["action"] == "cancel" and not job.state.get("provider", {}).get("id"):
            job.status = "cancelled"
    if cancelling and job.status not in TERMINAL:
        job.status = "cancelling"
    if job.status in TERMINAL:
        return
    if job.status in {"preparing", "evaluation_requested"}:
        _launch(s, job, "prepare")
    elif job.status in {"launch_requested", "evaluation_launch_requested"}:
        operation = "local-evaluation" if job.spec.get("environment") == "local" else "launch"
        _launch(s, job, operation)
    elif job.status == "running":
        _launch(s, job, "sync")
    elif job.status == "cancelling":
        if not runtime.read_state(job.id, "launch.json"):
            job.status = "cancelled"
        else:
            _launch(s, job, "cancel")
    job.updated_at = datetime.now(UTC)
