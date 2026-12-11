"""Run a Library recording's analysis on a rented GPU instead of this Mac.

The app's job (a Run of kind "analyse", params where="gpu") is the one people see: in the Library,
its Processing panel and Job history, with the GPU's own steps (getting a machine, installing,
loading models, finding who speaks, scoring sounds, cleaning up). Behind it is a remote job
(services/remote_jobs.py) that the coordinator (`make remote-worker`) drives; after every pass the
coordinator calls `sync_all`, which copies the remote job's steps onto the app's job and, when the
GPU's result is verified, brings the analysis into the Library: the same saved files a local
analysis writes (services/analysis.py), so finding laughs, building and splitting reuse it.
"""

from __future__ import annotations

import logging
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.errors import UserError
from ..core.remote_contract import Analysis, Artifact, JobSpec
from ..db import session_scope
from ..db.models import RemoteMediaJob, Run, Source, Tenant, User
from ..db.repo import finish_run, start_run
from .analysis import turns_file
from .moments import (
    ANALYSE,
    QUEUED,
    RUNNING,
    SNIPPET_SR,
    _busy,
    cache_dir,
    get_source,
    require_source_permission,
)
from .steps import GPU_ANALYSE, Tracker

logger = logging.getLogger(__name__)

GPU = "gpu"
LOG_LINES = 300


def _now() -> datetime:
    return datetime.now(UTC)


def start_remote_analysis(
    s: Session, tenant: Tenant, source_id: int, user: User | None, store: Any = None
) -> Run:
    """Queue a recording's analysis on a rented GPU. It costs money: owners and admins only."""
    from .library import _owner_or_admin
    from .remote_jobs import configuration_blockers, create_job, start_job

    _owner_or_admin(user)
    src = get_source(s, tenant, source_id)
    require_source_permission(src)
    if not (src.path or "").startswith("gs://"):
        raise UserError(f"{src.file_name} is only on this Mac; a remote GPU can't read it")
    blockers = configuration_blockers()
    if blockers:
        raise UserError("Remote processing isn't set up: " + ", ".join(blockers))
    running = _busy(s, src)
    if running is not None:
        raise UserError(f"{src.file_name} already has a job {running.status} (run {running.id})")
    speakers = len(src.upload_speakers) or None
    run = start_run(
        s, ANALYSE, src, {"by": user.handle if user else None, "speakers": speakers, "where": GPU}
    )
    run.status = QUEUED
    tracker = Tracker(GPU_ANALYSE)
    run.progress = {"step": "waiting for a GPU", "pct": 0, "stages": tracker.out(), "at": _now().isoformat()}
    s.flush()
    job = create_job(
        s,
        tenant,
        str(src.path),
        src.project_id,
        True,
        store,
        reprocess=True,
        library=True,
        num_speakers=speakers,
    )
    job.state = {**job.state, "only": GPU, "run_id": run.id}
    start_job(job)
    run.params = {**run.params, "remote_job": job.id}
    s.flush()
    logger.info("Queued the GPU analysis of %s (run %s, remote job %s)", src.file_name, run.id, job.id)
    return run


def _events(run: Run, job: RemoteMediaJob) -> list[tuple[str, str]]:
    """(when, what) in order: the coordinator's own steps around the pod's steps."""
    details: dict[str, Any] = job.state.get(GPU, {})
    out = [(run.started_at.isoformat(), "Waiting for a GPU")]
    if details.get("attempted_at"):
        name = details.get("gpu_type")
        out.append((details["attempted_at"], f"Starting the GPU machine{f' ({name})' if name else ''}"))
    for step in details.get("steps", []):
        if step.get("started_at"):
            out.append((step["started_at"], str(step["name"])))
    if details.get("termination_requested_at"):
        out.append((details["termination_requested_at"], "Removing the GPU machine"))
    return out


def _show(run: Run, job: RemoteMediaJob, extra: list[tuple[str, str]] | None = None) -> Tracker:
    tracker = Tracker(GPU_ANALYSE)
    log: list[dict[str, str]] = []
    for at, text in [*_events(run, job), *(extra or [])]:
        when = datetime.fromisoformat(at.replace("Z", "+00:00"))
        tracker.see(text, when)
        if len(log) < LOG_LINES:
            log.append({"at": when.isoformat(), "text": text})
    current = tracker.plan[tracker.at].label if tracker.at >= 0 else "Waiting for a GPU"
    detail = (job.progress or {}).get("step")
    run.progress = {
        "step": f"{current}: {detail}" if detail and detail.lower() != current.lower() else current,
        "pct": round(100 * max(0, tracker.at) / len(tracker.plan)),
        "stages": tracker.out(),
        "log": log,
        "at": _now().isoformat(),
    }
    return tracker


def bring_in(src: Source, run: Run, job: RemoteMediaJob, store: Any) -> dict[str, Any]:
    """Save the GPU's analysis where a local analysis would be: who speaks when, and (when the
    GPU sent them) the sound scores plus the 16 kHz audio the moments' snippets are cut from."""
    import json

    from .remote_stages import read_artifact_json

    spec = JobSpec.model_validate(job.spec)
    done = store.read_json(job.state[GPU]["result_uri"])
    artifacts = [Artifact.model_validate(a) for a in done["artifacts"]]
    folder = cache_dir(src)
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        manifest = next(a for a in artifacts if a.uri.endswith("/analysis.json"))
        analysis = Analysis.model_validate(read_artifact_json(store, manifest, Path(tmp)))
        if analysis.job_id != spec.job_id:
            raise ValueError("the analysis belongs to another job")
        turns = [(t.start_ms / 1000, t.end_ms / 1000, t.speaker or "unknown") for t in analysis.turns]
        path = turns_file(src, run.params.get("speakers"))
        part = path.with_name(path.name + ".part")
        part.write_text(json.dumps(turns), encoding="utf-8")
        part.replace(path)
        scores = next((a for a in artifacts if a.uri.endswith("/scores.npz")), None)
        if scores is not None:
            local = Path(tmp) / "scores.npz"
            store.download(scores, local)
            with np.load(local) as saved:
                for name in saved.files:
                    np.save(folder / f"{name}.npy", saved[name].astype(np.float32))
            _audio16k(src, folder)
    return {"turns": len(turns), "scores": scores is not None}


def _audio16k(src: Source, folder: Path) -> None:
    """The 16 kHz copy moments are played from (a local analysis writes it while scoring)."""
    import soundfile as sf

    from ..core.media import local_media
    from ..pipeline.audio import load_audio, resample

    if (folder / "audio16k.wav").is_file() or not src.path:
        return
    y, sr = load_audio(local_media(src.path))
    sf.write(folder / "audio16k.wav", resample(y, sr, SNIPPET_SR), SNIPPET_SR, subtype="PCM_16")


def sync(s: Session, job: RemoteMediaJob, store: Any) -> None:
    """Copy a remote analysis's state onto its app job; bring the result in once it is verified."""
    from .remote_jobs import TERMINAL, cancel_job

    run = s.get(Run, job.state.get("run_id"))
    if run is None or run.kind != ANALYSE:
        return
    if run.status not in (QUEUED, RUNNING):  # cancelled in the app: stop the GPU too
        if job.status not in TERMINAL and job.status != "cancelling":
            cancel_job(job)
            logger.info("run %s was stopped: cancelling remote job %s", run.id, job.id)
        return
    if job.status == "queued" and not job.state.get(GPU, {}).get("attempted_at"):
        run.status = QUEUED
    elif job.status in ("launching", "running", "cleaning_up", "reconciling", "cancelling", "completed"):
        run.status = RUNNING
    if job.status == "failed":
        _show(run, job)
        finish_run(run, job.error or "the GPU stage failed")
        return
    if job.status == "cancelled":
        _show(run, job)
        finish_run(run, "cancelled")
        return
    if job.status != "completed":
        _show(run, job)
        return
    started = _now().isoformat()
    _show(run, job, [(started, "Bringing the analysis into the Library")])
    s.flush()
    src = s.get_one(Source, run.source_id)
    got = bring_in(src, run, job, store)
    tracker = _show(run, job, [(started, "Bringing the analysis into the Library")])
    tracker.finish()
    end = f"Done: {got['turns']} speaker turns" + ("" if got["scores"] else "; sounds are scored on this Mac")
    shown = run.progress or {}
    log = [*shown.get("log", []), {"at": _now().isoformat(), "text": end}]
    run.progress = {**shown, "step": "done", "pct": 100, "stages": tracker.out(), "log": log}
    run.params = {**run.params, "turns": got["turns"]}
    finish_run(run)


def sync_all(store: Any = None) -> int:
    """After a coordinator pass: every remote analysis started from the Library, each on its own."""
    from ..core.remote_storage import RemoteStorage
    from .remote_jobs import TERMINAL

    with session_scope() as s:
        ids = [
            job_id
            for job_id, state in s.execute(select(RemoteMediaJob.id, RemoteMediaJob.state))
            if (state or {}).get("run_id") and not (state or {}).get("synced")
        ]
    if not ids:
        return 0
    store = store or RemoteStorage()
    for job_id in ids:
        try:
            with session_scope() as s:
                job = s.get_one(RemoteMediaJob, job_id)
                sync(s, job, store)
                run = s.get(Run, job.state.get("run_id"))
                if run is None or (run.status not in (QUEUED, RUNNING) and job.status in TERMINAL):
                    job.state = {**job.state, "synced": True}
        except Exception as exc:
            logger.error("Could not bring remote job %s into the Library (%s)", job_id, type(exc).__name__)
            with session_scope() as s:
                job = s.get_one(RemoteMediaJob, job_id)
                run = s.get(Run, job.state.get("run_id"))
                if run is not None and run.status in (QUEUED, RUNNING) and job.status == "completed":
                    finish_run(run, f"could not bring the analysis in ({type(exc).__name__})")
    return len(ids)
