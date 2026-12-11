"""Run a Library recording's analysis, or its split by speaker, on rented machines instead of this Mac.

A split runs the analysis on a GPU, then a CPU machine makes the clip list (services/split.py's
own code: solo stretches, transcribed, cut at pauses, laughs tagged); the Library cuts the audio
and saves the clips with the same import a split here uses.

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
from ..core.remote_storage import RemoteStorage
from ..core.settings import get_settings
from ..db import session_scope
from ..db.models import RemoteMediaJob, Run, Source, Tenant, User
from ..db.repo import finish_run, start_run
from .analysis import turns_file
from .moments import (
    ANALYSE,
    QUEUED,
    RUNNING,
    SNIPPET_SR,
    SPLIT,
    _busy,
    cache_dir,
    get_source,
    require_source_permission,
)
from .steps import CPU_ANALYSE, CPU_SPLIT, GPU_ANALYSE, GPU_SPLIT, Tracker

logger = logging.getLogger(__name__)

GPU = "gpu"
CPU = "cpu"
PLAN = {ANALYSE: GPU_ANALYSE, SPLIT: GPU_SPLIT}
CPU_PLAN = {ANALYSE: CPU_ANALYSE, SPLIT: CPU_SPLIT}
LOG_LINES = 300


def _now() -> datetime:
    return datetime.now(UTC)


def on_cpu(run: Run) -> bool:
    """A "Remote CPU" job: its analysis on a rented CPU machine, not a GPU."""
    return (run.params or {}).get("machine") == CPU


def plan_of(run: Run) -> str:
    return (CPU_PLAN if on_cpu(run) else PLAN)[run.kind]


def start_remote_analysis(
    s: Session, tenant: Tenant, source_id: int, user: User | None, store: Any = None
) -> Run:
    """Queue a recording's analysis on a rented GPU. It costs money: owners and admins only."""
    return start_remote(s, tenant, source_id, user, ANALYSE, store)


def start_remote(
    s: Session,
    tenant: Tenant,
    source_id: int,
    user: User | None,
    kind: str,
    store: Any = None,
    machine: str = GPU,
) -> Run:
    """Queue an analysis (GPU) or a split by speaker (GPU, then a CPU machine) on rented machines;
    with machine="cpu", all of it on a rented CPU machine (slower, no GPU needed). It costs money:
    owners and admins only."""
    from .analysis import diarization_args
    from .library import _owner_or_admin
    from .remote_jobs import configuration_blockers, create_job, start_job
    from .remote_stages import SPLIT_SETTINGS, SPLIT_THREADS
    from .split import detect_args, voice_names

    _owner_or_admin(user)
    src = get_source(s, tenant, source_id)
    require_source_permission(src)
    if not (src.path or "").startswith("gs://"):
        raise UserError(f"{src.file_name} is only on this Mac; a rented machine can't read it")
    if machine == CPU and not get_settings().remote_shared_machines:
        raise UserError("Remote CPU runs on the shared machines, which are switched off")
    blockers = configuration_blockers()
    if blockers:
        raise UserError("Remote processing isn't set up: " + ", ".join(blockers))
    running = _busy(s, src)
    if running is not None:
        raise UserError(f"{src.file_name} already has a job {running.status} (run {running.id})")
    speakers = len(src.upload_speakers) or None
    # a split of a recording already analysed on a rented machine: only the clip list is left
    reused = _reusable_analysis(s, src, speakers) if kind == SPLIT else None
    params = {"by": user.handle if user else None, "speakers": speakers, "where": GPU}  # where: rented
    if machine == CPU:
        params["machine"] = CPU
    if reused is not None:
        params["resumed_from"] = reused[0].id
    run = start_run(s, kind, src, params)
    run.status = QUEUED
    tracker = Tracker(plan_of(run))
    waiting = "waiting for a CPU machine" if machine == CPU else "waiting for a GPU"
    run.progress = {"step": waiting, "pct": 0, "stages": tracker.out(), "at": _now().isoformat()}
    s.flush()
    if reused is not None:
        job = reused[1]
    else:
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
            device="cpu" if machine == CPU else "cuda",
        )
    if kind == SPLIT:  # what the CPU machine needs to make the same clip list a split here makes
        store = store or RemoteStorage()
        args = diarization_args(speakers)
        store.put_json(
            f"{job.spec['output_uri']}/{SPLIT_SETTINGS}",
            {
                "run_id": run.id,
                "source_id": src.id,
                "names": voice_names(src, 8),
                "detect": detect_args(args),
                "vosk_model": str(args.vosk_model),
                "threads": SPLIT_THREADS,
            },
        )
        job.state = {**job.state, "mode": "split", "run_id": run.id}
    else:
        job.state = {**job.state, "only": GPU, "run_id": run.id}
    if machine == CPU and reused is None:  # both stages on one shared CPU machine (remote_lanes)
        job.state = {**job.state, "machine": CPU}
    if get_settings().remote_shared_machines:  # one GPU and one CPU machine for all recordings
        job.state = {**job.state, "lanes": True}
    if reused is not None:
        _clip_list_next(job)
    else:
        start_job(job)
    run.params = {**run.params, "remote_job": job.id}
    s.flush()
    logger.info("Queued the remote %s of %s (run %s, remote job %s)", kind, src.file_name, run.id, job.id)
    return run


def _reusable_analysis(s: Session, src: Source, speakers: int | None) -> tuple[Run, RemoteMediaJob] | None:
    """The latest analysis of this recording done on a rented machine whose verified result a
    split can carry on from: the same audio, the same number of voices, the same models."""
    from ..core.media import digest_file
    from ..core.remote_contract import AnalysisOptions, canonical_gcs_uri
    from ..core.settings import get_settings

    settings = get_settings()
    try:
        uri = canonical_gcs_uri(str(src.path), settings.gcs_bucket)
    except ValueError:
        return None
    voices = speakers or AnalysisOptions.model_fields["num_speakers"].default
    categories = digest_file(settings.categories_path)
    done = s.scalars(
        select(Run)
        .where(Run.source_id == src.id, Run.kind == ANALYSE, Run.status == "done")
        .order_by(Run.id.desc())
    )
    for run in done:
        job = s.get(RemoteMediaJob, (run.params or {}).get("remote_job"))
        if (
            job is None
            or job.status != "completed"
            or job.state.get("only") != GPU
            or not job.state.get(GPU, {}).get("verified")
        ):
            continue
        spec = JobSpec.model_validate(job.spec)
        if (
            spec.source.uri == uri
            and spec.options.num_speakers == voices
            and spec.options.diarization_model == settings.remote_diarization_model
            and spec.options.categories_sha256 == categories
        ):
            return run, job
    return None


def _clip_list_next(job: RemoteMediaJob) -> None:
    """Carry an analysed recording's remote job on to its clip list: a new CPU attempt (the folder
    of any earlier one keeps its files), its verified analysis kept as it is."""
    state = {k: v for k, v in job.state.items() if k not in ("only", "synced", "failure", "machine")}
    before = state.get(CPU) or {}
    if before:
        state.setdefault("history", []).append({"stage": CPU, **before})
    state["stage"], state[CPU] = CPU, {"attempt": int(before.get("attempt", 0)) + 1}
    job.state, job.status, job.error, job.progress = state, "queued", None, {}


def resume_remote(s: Session, tenant: Tenant, old: Run, user: User | None) -> Run | None:
    """Try again from the last verified stage: a split whose GPU part was verified but whose CPU
    machine failed gets only a new CPU machine (the same remote job, its GPU result kept).
    None when there is nothing to carry on from (then the caller starts over)."""
    from .library import _owner_or_admin
    from .remote_jobs import configuration_blockers, start_job
    from .remote_stages import SPLIT_SETTINGS

    job = s.get(RemoteMediaJob, (old.params or {}).get("remote_job"))
    if (
        job is None
        or old.kind != SPLIT
        or job.state.get("mode") != "split"
        or job.state.get("stage") != CPU
        or not job.state.get(GPU, {}).get("verified")
        or job.status not in ("failed", "cancelled")
    ):
        return None
    _owner_or_admin(user)
    blockers = configuration_blockers()
    if blockers:
        raise UserError("Remote processing isn't set up: " + ", ".join(blockers))
    src = get_source(s, tenant, old.source_id or 0)
    running = _busy(s, src)
    if running is not None:
        raise UserError(f"{src.file_name} already has a job {running.status} (run {running.id})")
    params = {
        k: v for k, v in (old.params or {}).items() if k in ("speakers", "where", "machine", "remote_job")
    }
    run = start_run(s, SPLIT, src, {**params, "by": user.handle if user else None, "resumed_from": old.id})
    run.status = QUEUED
    run.progress = {"step": "starting a CPU machine", "pct": 0, "stages": Tracker(plan_of(run)).out()}
    s.flush()
    store = RemoteStorage()
    uri = f"{job.spec['output_uri']}/{SPLIT_SETTINGS}"
    settings = store.read_json(uri) or {}
    store.put_json(uri, {**settings, "run_id": run.id}, mutable=True)  # the clips are this run's
    job.state = {k: v for k, v in job.state.items() if k != "synced"} | {"run_id": run.id}
    start_job(job)
    s.flush()
    logger.info("run %s: the CPU part of run %s again, with its GPU result", run.id, old.id)
    return run


def _events(run: Run, job: RemoteMediaJob) -> list[tuple[str, str]]:
    """(when, what) in order: the coordinator's own steps around each machine's steps."""
    resumed = (run.params or {}).get("resumed_from")
    cpu = on_cpu(run)
    if resumed:  # the GPU part was done by an earlier run: only the CPU machine's steps are this run's
        out = [(run.started_at.isoformat(), f"Using the analysis from run {resumed}")]
    else:
        out = [(run.started_at.isoformat(), "Waiting for a CPU machine" if cpu else "Waiting for a GPU")]
    for stage in (CPU,) if resumed else (GPU, CPU):
        details: dict[str, Any] = job.state.get(stage, {})
        machine = stage.upper()
        if details.get("lane"):
            out += _lane_events(job, stage, details)
        elif details.get("attempted_at"):
            name = details.get("gpu_type") if stage == GPU else None
            out.append(
                (details["attempted_at"], f"Starting the {machine} machine{f' ({name})' if name else ''}")
            )
        for step in details.get("steps", []):
            if step.get("started_at"):
                out.append((step["started_at"], str(step["name"])))
        if details.get("termination_requested_at"):
            out.append((details["termination_requested_at"], f"Removing the {machine} machine"))
    return out


def _lane_events(job: RemoteMediaJob, stage: str, details: dict[str, Any]) -> list[tuple[str, str]]:
    """A recording on a shared machine: waiting for it, and the machine's own start and set-up
    only when those happened after the recording joined its queue (otherwise it was ready)."""
    from sqlalchemy.orm import object_session

    queued = details.get("queued_at")
    out = [(queued, "Waiting for the CPU machine")] if stage == CPU and queued else []
    s = object_session(job)
    lane = s.get(RemoteMediaJob, details["lane"]) if s is not None else None
    if lane is None or not queued:
        return out
    kind = str(lane.state.get("stage", stage))  # the machine's: a CPU one may analyse too
    machine: dict[str, Any] = lane.state.get(kind, {})
    since = _when(queued)
    if machine.get("attempted_at") and _when(machine["attempted_at"]) >= since:
        name = machine.get("gpu_type") if kind == GPU else None
        out.append(
            (machine["attempted_at"], f"Starting the {kind.upper()} machine{f' ({name})' if name else ''}")
        )
        out += [
            (step["started_at"], str(step["name"]))
            for step in machine.get("steps", [])
            if step.get("started_at")
        ]
    return out


def _when(at: str) -> datetime:
    when = datetime.fromisoformat(at.replace("Z", "+00:00"))
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def _show(run: Run, job: RemoteMediaJob, extra: list[tuple[str, str]] | None = None) -> Tracker:
    tracker = Tracker(plan_of(run))
    log: list[dict[str, str]] = []
    for at, text in [*_events(run, job), *(extra or [])]:
        when = _when(at)
        tracker.see(text, when)
        if len(log) < LOG_LINES:
            log.append({"at": when.isoformat(), "text": text})
    current = tracker.plan[max(0, tracker.at)].label
    detail = (job.progress or {}).get("step")
    stage = str(job.state.get("stage", GPU))
    mine: dict[str, Any] = job.state.get(stage, {})
    if mine.get("lane") and not mine.get("started_at") and mine.get("ahead"):
        # in line on a shared machine: whatever the machine did meanwhile isn't this job's step
        kind = CPU if on_cpu(run) else stage
        current, detail = f"Waiting for the {kind.upper()} machine", (job.progress or {}).get("step")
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


def bring_in_clips(src: Source, run: Run, job: RemoteMediaJob, store: Any) -> dict[str, Any]:
    """Cut and save the clips the CPU machine listed, with the import a split here uses (the
    clips are drafts, or approved by "auto" when the project approves automatically)."""
    import json

    from ..core.settings import get_settings
    from ..db.models import Project
    from .split import _ingest

    done = store.read_json(job.state[CPU]["result_uri"])
    artifacts = [Artifact.model_validate(a) for a in done["artifacts"]]
    out = get_settings().data / "build" / f"split-{run.id}"
    out.mkdir(parents=True, exist_ok=True)
    listed = next(a for a in artifacts if a.uri.endswith("/metadata.jsonl"))
    store.download(listed, out / "metadata.jsonl")
    with tempfile.TemporaryDirectory() as tmp:
        from .remote_stages import read_artifact_json

        info = read_artifact_json(
            store, next(a for a in artifacts if a.uri.endswith("/split.json")), Path(tmp)
        )
    rows = [
        json.loads(line) for line in (out / "metadata.jsonl").read_text(encoding="utf-8").splitlines() if line
    ]
    for r in rows:
        r["source_file"] = src.file_name
    (out / "metadata.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8"
    )
    (out / "turns.json").write_text(json.dumps(info["turns"]), encoding="utf-8")
    with session_scope() as s:
        project = s.get_one(Project, src.project_id)
        auto, tenant_id = project.auto_approve, project.tenant_id
    stats: dict[str, int] = dict(info.get("stats") or {})
    _ingest(src.id, out, src.file_name, run.id, rows, auto, tenant_id, stats, lambda *_: None)
    with session_scope() as s:
        added = (s.get_one(Run, run.id).params or {}).get("added", 0)
    voices = len(info.get("voices") or [])
    return {
        "clips": len(rows),
        "found": stats.get("clips", len(rows)),
        "voices": voices,
        "added": added,
        "stats": stats,
    }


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
    if run is None or run.kind not in PLAN:
        return
    if run.status not in (QUEUED, RUNNING):  # cancelled in the app: stop the GPU too
        if job.status not in TERMINAL and job.status != "cancelling":
            cancel_job(job)
            logger.info("run %s was stopped: cancelling remote job %s", run.id, job.id)
        return
    gpu = job.state.get(GPU, {})
    if job.status == "queued" and job.state.get("stage", GPU) == GPU and not gpu.get("attempted_at"):
        # in line for the shared GPU machine, or behind another recording's own machine; the
        # next in line (its machine starting up for it) counts as running
        run.status = RUNNING if gpu.get("ahead") == 0 else QUEUED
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
    what = (
        "Bringing the clips into the Library"
        if run.kind == SPLIT
        else "Bringing the analysis into the Library"
    )
    _show(run, job, [(started, what)])
    s.commit()  # people see the import begin; saving many clips takes a while
    src = s.get_one(Source, run.source_id)
    got = bring_in(src, run, job, store)
    if run.kind == SPLIT:
        got.update(bring_in_clips(src, run, job, store))
    tracker = _show(run, job, [(started, what)])
    tracker.finish()
    if run.kind == SPLIT:
        end = f"Done: {got['clips']} clips from {got['voices']} voices ({got['added']} new)"
    else:
        end = f"Done: {got['turns']} speaker turns" + (
            "" if got["scores"] else "; sounds are scored on this Mac"
        )
    shown = run.progress or {}
    log = [*shown.get("log", []), {"at": _now().isoformat(), "text": end}]
    run.progress = {**shown, "step": "done", "pct": 100, "stages": tracker.out(), "log": log}
    run.params = {
        **run.params,
        **{k: got[k] for k in ("turns", "clips", "found", "added", "stats") if k in got},
    }
    finish_run(run)


def sync_all(store: Any = None) -> int:
    """After a coordinator pass: every remote analysis started from the Library, each on its own."""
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
                # locked: the coordinator's own pass runs alongside (worker/remote.py)
                job = s.get_one(RemoteMediaJob, job_id, with_for_update=True)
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
