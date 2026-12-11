"""Keeping jobs (scan, build, speaker split) from getting lost or stuck.

The worker runs `recover` when it starts and then every minute:
- a queued run whose message is no longer waiting in the queue (the worker set it aside, e.g. it
  was running older code; Redis was emptied) is sent again, up to MAX_SENDS times, then failed;
- a running run that stopped reporting (its worker was stopped or restarted mid-job) is queued
  again if its job carries on from where it got to (speaker split), up to MAX_RESUMES times,
  else marked interrupted.
People can also cancel a queued or running run, or start a failed one again (retry).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.errors import UserError
from ..db.models import Run, Source, Tenant, User
from ..db.repo import finish_run
from .clips import require_writer
from .moments import (
    ANALYSE,
    BUILD,
    INTERRUPTED,
    QUEUED,
    RUNNING,
    SCAN,
    SILENT_AFTER,
    SPLIT,
    Enqueue,
    _queue,
    get_source,
)

logger = logging.getLogger(__name__)

MAX_SENDS = 3
MAX_RESUMES = 2
LOST_AFTER = timedelta(minutes=1)  # a message has had time to reach the queue by then
RESUMABLE = (SPLIT,)  # jobs that keep checkpoints and carry on after a restart


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(t: datetime) -> datetime:
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def _send(run: Run, enqueue: Enqueue, why: str) -> None:
    sent = enqueue(run.kind, run.id)
    run.params = {**run.params, "message": sent, "sends": int(run.params.get("sends", 0)) + 1}
    logger.warning("run %s (%s): %s; sent to the worker again", run.id, run.kind, why)


def recover(s: Session, enqueue: Enqueue, waiting: Callable[[str], bool]) -> dict[str, int]:
    """Re-send or fail runs the worker will never get to. `waiting(message)`: is that message
    still in the queue (or being worked on)? Returns what was done, for the log."""
    done = {"resent": 0, "resumed": 0, "failed": 0}
    now = _now()
    runs = s.scalars(
        select(Run).where(
            Run.status.in_((QUEUED, RUNNING)),
            Run.kind.in_((ANALYSE, SCAN, BUILD, SPLIT)),
            Run.progress.is_not(None),  # started from the app (a terminal run has no worker)
        )
    ).all()
    for run in runs:
        params: dict[str, Any] = run.params or {}
        if params.get("where") == "gpu":  # not on a worker here: the remote coordinator's
            continue
        if run.status == QUEUED:
            if now - _aware(run.started_at) < LOST_AFTER:
                continue
            message = params.get("message")
            if message and waiting(str(message)):
                continue
            if int(params.get("sends", 0)) >= MAX_SENDS:
                finish_run(run, f"never started: sent to the worker {MAX_SENDS} times. Is it running?")
                done["failed"] += 1
                continue
            _send(run, enqueue, "its message was lost")
            done["resent"] += 1
        else:
            beat = (run.progress or {}).get("at")
            if not beat or now - datetime.fromisoformat(beat) <= SILENT_AFTER:
                continue
            resumes = int(params.get("resumes", 0))
            if run.kind in RESUMABLE and resumes < MAX_RESUMES:
                run.status = QUEUED
                run.params = {**params, "resumes": resumes + 1}
                run.progress = {"step": "carrying on after a worker restart", "pct": 0}
                _send(run, enqueue, "its worker stopped mid-job")
                done["resumed"] += 1
            else:
                finish_run(run, INTERRUPTED)
                done["failed"] += 1
    s.flush()
    if any(done.values()):
        logger.info("job recovery: %s", done)
    return done


def _run_of(s: Session, tenant: Tenant, run_id: int) -> Run:
    run = s.get(Run, run_id)
    if run is None or run.source_id is None:
        raise UserError(f"no job {run_id}")
    get_source(s, tenant, run.source_id)  # another team's job is not found
    return run


def cancel(s: Session, tenant: Tenant, user: User | None, run_id: int) -> Run:
    """Stop a queued or running job. A running one stops at its next step; what it already
    saved (clips, scores) stays."""
    require_writer(user)
    run = _run_of(s, tenant, run_id)
    if run.status not in (QUEUED, RUNNING):
        raise UserError(f"job {run_id} has already {'finished' if run.status == 'done' else 'stopped'}")
    finish_run(run, f"cancelled by {user.name if user else 'the owner'}")
    s.flush()
    logger.info("run %s (%s) cancelled by %s", run.id, run.kind, user.handle if user else "nobody")
    return run


def retry(s: Session, tenant: Tenant, user: User | None, run_id: int, enqueue: Enqueue) -> Run:
    """Start a stopped job again with the same settings (a split carries on from its checkpoints)."""
    require_writer(user)
    old = _run_of(s, tenant, run_id)
    if old.status != "failed":
        raise UserError(f"job {run_id} has not failed or been cancelled")
    src = s.get_one(Source, old.source_id)
    if (old.params or {}).get("where") == "gpu":  # on rented machines again
        from .remote_library import resume_remote, start_remote

        assert old.source_id is not None
        machine = str((old.params or {}).get("machine") or "gpu")
        return resume_remote(s, tenant, old, user) or start_remote(
            s, tenant, old.source_id, user, old.kind, machine=machine
        )
    params = {k: v for k, v in (old.params or {}).items() if k not in ("message", "sends", "resumes")}
    params["by"] = user.handle if user else None
    run = _queue(s, src, old.kind, params, enqueue)
    logger.info("run %s (%s) started again as run %s", old.id, old.kind, run.id)
    return run


def queue_positions(s: Session) -> dict[int, int]:
    """For each queued run, how many jobs are ahead of it on its worker (the one running included).
    Scans and builds share one worker; analyses and speaker splits have their own (worker/tasks.py)."""
    lane = {SCAN: "default", BUILD: "default", SPLIT: "speakers", ANALYSE: "speakers"}
    busy = [
        r
        for r in s.scalars(select(Run).where(Run.status.in_((QUEUED, RUNNING)), Run.kind.in_(lane)))
        if (r.params or {}).get("where") != "gpu"  # on a rented GPU, not in these lines
    ]
    ahead: dict[int, int] = {}
    seen: dict[str, int] = {}
    for r in sorted(busy, key=lambda r: (r.status != RUNNING, r.id)):  # running ones are first in line
        q = lane[r.kind]
        if r.status == QUEUED:
            ahead[r.id] = seen.get(q, 0)
        seen[q] = seen.get(q, 0) + 1
    return ahead
