"""Candidate moments of a recording: find them (scan), answer them (yes / no), and cut clips from
the yes answers (build). Scan and build are jobs: the API queues them, a worker runs them, and the
run row carries their progress."""

from __future__ import annotations

import io
import logging
import re
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..core.categories import Category, event_categories
from ..core.errors import UserError
from ..core.logging import bind_context, reset_context
from ..core.media import local_media, signed_url, store_file
from ..core.settings import get_settings
from ..db import session_scope
from ..db.models import (
    ACCEPTED,
    PENDING,
    REJECTED,
    Clip,
    ClipMoment,
    Moment,
    Project,
    Run,
    Source,
    Tenant,
    User,
)
from ..db.repo import finish_run, start_run
from .clips import ClipNotFoundError, require_writer
from .steps import Tracker, build_pct

logger = logging.getLogger(__name__)

SCAN, BUILD, SPLIT, ANALYSE = "find", "build", "split", "analyse"
APP_JOBS = (ANALYSE, SCAN, BUILD, SPLIT)  # the jobs people start from the app
_JOB_NAMES = {SCAN: "scan", BUILD: "build", SPLIT: "speaker split", ANALYSE: "analysis"}
QUEUED, RUNNING = "queued", "running"
SNIPPET_SR = 16000
SNIPPET_PAD_S = 4.0  # context before and after a moment, so the listener hears what led up to it
NEAR_MS = 2000  # a candidate this close to a known moment is the same laugh
STALE_AFTER = timedelta(hours=2)  # a job "running" longer than this is treated as dead
# a live job's process stamps its run every HEARTBEAT_S; a run not stamped for SILENT_AFTER lost
# its worker (stopped or restarted) and may be started again: the work done so far is kept
HEARTBEAT_S = 30.0
SILENT_AFTER = timedelta(minutes=3)
INTERRUPTED = (
    "interrupted: the worker stopped during this job (restarted?). Start it again: it carries on "
    "from where it got to."
)


class JobAlreadyRunningError(UserError):
    pass


class NothingToBuildError(UserError):
    pass


class JobCancelledError(Exception):
    """Raised inside a job when a person cancelled it; the job stops quietly."""


class QueueUnavailableError(UserError):
    pass


# sends a run to the worker; returns the queue's id for the message (None: not trackable)
Enqueue = Callable[[str, int], "str | None"]


def _now() -> datetime:
    return datetime.now(UTC)


def default_category() -> Category:
    """The first enabled event category (laughter for now)."""
    cats = [c for c in event_categories() if c.enabled]
    if not cats:
        raise UserError("categories.yaml has no enabled event category")
    return cats[0]


def get_source(s: Session, tenant: Tenant, source_id: int) -> Source:
    src = s.scalar(
        select(Source)
        .join(Project, Source.project_id == Project.id)
        .where(Source.id == source_id, Project.tenant_id == tenant.id)
    )
    if src is None:
        raise ClipNotFoundError(f"recording {source_id} not found")
    return src


def get_moment(s: Session, tenant: Tenant, moment_id: int) -> Moment:
    m = s.get(Moment, moment_id)
    if m is None:
        raise ClipNotFoundError(f"moment {moment_id} not found")
    get_source(s, tenant, m.source_id)  # same tenant, else "not found"
    return m


def cache_dir(src: Source) -> Path:
    """Score cache of a recording: <data>/scores/<sha256 prefix>/ (keyed by content, not name)."""
    return get_settings().data / "scores" / src.sha256[:16]


# --- moments -----------------------------------------------------------------------------------


@dataclass
class MomentRow:
    moment: Moment
    clip_ids: list[int]


def list_moments(s: Session, tenant: Tenant, source_id: int, category: str | None = None) -> list[MomentRow]:
    """Every moment of a recording in time order, with the current clips cut from it."""
    src = get_source(s, tenant, source_id)
    cat = category or default_category().name
    rows = s.scalars(
        select(Moment).where(Moment.source_id == src.id, Moment.category == cat).order_by(Moment.anchor_ms)
    ).all()
    clips: dict[int, list[int]] = {}
    # the links alone, in one query: loading each clip (or its moments, lazily, one round trip of
    # ~140 ms to a hosted Postgres each) took minutes for a recording split into a thousand clips
    links = s.execute(
        select(ClipMoment.moment_id, ClipMoment.clip_id)
        .join(Clip, Clip.id == ClipMoment.clip_id)
        .where(Clip.source_id == src.id, Clip.is_current)
    )
    for moment_id, clip_id in links:
        clips.setdefault(moment_id, []).append(clip_id)
    out = [MomentRow(m, sorted(clips.get(m.id, []))) for m in rows]
    return _merge_near(out)


def _merge_near(rows: list[MomentRow]) -> list[MomentRow]:
    """A marked moment and the detector's region for the same laugh are shown once: the one with
    a decision (or a clip) wins."""
    kept: list[MomentRow] = []
    for r in rows:
        prev = kept[-1] if kept else None
        if prev and abs(_peak_ms(r.moment) - _peak_ms(prev.moment)) < NEAR_MS:
            if _weight(r) > _weight(prev):
                kept[-1] = r
            kept[-1].clip_ids = sorted(set(prev.clip_ids) | set(r.clip_ids))
            continue
        kept.append(r)
    return kept


def _weight(r: MomentRow) -> int:
    return (2 if r.clip_ids else 0) + (1 if r.moment.decision != PENDING else 0)


def _peak_ms(m: Moment) -> int:
    return m.peak_ms if m.peak_ms is not None else m.anchor_ms


def decide(s: Session, moment: Moment, user: User | None, decision: str) -> Moment:
    """A person's answer: accepted (is the emotion), rejected (is not), or pending (undo)."""
    require_writer(user)
    if decision not in (ACCEPTED, REJECTED, PENDING):
        raise UserError(f"decision must be {ACCEPTED}, {REJECTED} or {PENDING}")
    moment.decision = decision
    undone = decision == PENDING
    moment.decided_by = None if undone else "human"
    moment.reviewer = None if undone or user is None else user.handle
    moment.decided_by_user_id = None if undone or user is None else user.id
    moment.decided_at = None if undone else _now()
    moment.decision_reason = None if undone else "answered in the moments page"
    s.flush()
    logger.info(
        "moment %s at %.1f s: %s by %s",
        moment.id,
        moment.anchor_ms / 1000,
        decision,
        user.handle if user else "nobody",
    )
    return moment


def snippet_playback(s: Session, moment: Moment) -> str:
    """Cache the context snippet privately and issue a fresh playback URL."""
    from tempfile import TemporaryDirectory

    src = s.get_one(Source, moment.source_id)
    key = f"snippet-v1:{src.sha256}:{moment.start_ms}:{moment.end_ms}:{_peak_ms(moment)}"
    if moment.snippet_key == key and moment.snippet_uri:
        return signed_url(moment.snippet_uri)
    with TemporaryDirectory() as folder:
        path = Path(folder) / "snippet.wav"
        path.write_bytes(snippet_wav(s, moment))
        uri = store_file(path, f"tenants/{src.project.tenant_id}/projects/{src.project_id}/snippets")
    moment.snippet_uri, moment.snippet_key = uri, key
    s.flush()
    return signed_url(uri)


def snippet_wav(s: Session, moment: Moment) -> bytes:
    """The moment with a few seconds around it, as a 16 kHz mono WAV."""
    import soundfile as sf

    src = s.get(Source, moment.source_id)
    assert src is not None
    a = max(0.0, moment.start_ms / 1000 - SNIPPET_PAD_S)
    b = max(moment.end_ms, _peak_ms(moment)) / 1000 + SNIPPET_PAD_S
    cached = cache_dir(src) / "audio16k.wav"
    if cached.is_file():
        y, sr = sf.read(str(cached), start=int(a * SNIPPET_SR), stop=int(b * SNIPPET_SR), dtype="float32")
    else:
        if not src.path or not local_media(src.path).is_file():
            raise ClipNotFoundError(f"the audio of {src.file_name} is not on this machine")
        from ..pipeline.identity import snippet_bytes

        return snippet_bytes(local_media(src.path), a, b)
    buf = io.BytesIO()
    sf.write(buf, y, sr, format="WAV", subtype="PCM_16")
    return buf.getvalue()


# --- jobs --------------------------------------------------------------------------------------


def _busy(s: Session, src: Source) -> Run | None:
    run = s.scalar(
        select(Run)
        .where(
            Run.source_id == src.id,
            Run.status.in_((QUEUED, RUNNING)),
            Run.kind.in_(APP_JOBS),
            Run.progress.is_not(None),  # queued by the app (a terminal run reports no progress)
        )
        .order_by(Run.id.desc())
        .limit(1)
    )
    if run is None:
        return None
    if (run.params or {}).get("where") == "gpu":  # the remote coordinator looks after these
        return run
    beat = (run.progress or {}).get("at")
    if run.status == RUNNING and beat:
        if _now() - datetime.fromisoformat(beat) > SILENT_AFTER:
            finish_run(run, INTERRUPTED)
            return None
        return run
    started = run.started_at if run.started_at.tzinfo else run.started_at.replace(tzinfo=UTC)
    if _now() - started > STALE_AFTER:
        finish_run(run, "abandoned: no progress for over 2 hours (was the worker stopped?)")
        return None
    return run


def latest_runs(s: Session, src: Source) -> list[Run]:
    """The last scan, build and speaker split of a recording, newest first."""
    out = []
    for kind in APP_JOBS:
        r = s.scalar(
            select(Run)
            .where(Run.source_id == src.id, Run.kind == kind, Run.progress.is_not(None))
            .order_by(Run.id.desc())
            .limit(1)
        )
        if r is not None:
            out.append(r)
    return sorted(out, key=lambda r: -r.id)


def _queue(s: Session, src: Source, kind: str, params: dict[str, Any], enqueue: Enqueue) -> Run:
    running = _busy(s, src)
    if running is not None:
        raise JobAlreadyRunningError(
            f"a {_JOB_NAMES.get(running.kind, 'build')} of {src.file_name} is already "
            f"{running.status} (run {running.id})"
        )
    run = start_run(s, kind, src, params)
    run.status = QUEUED
    run.progress = {"step": "waiting for a worker", "pct": 0}
    s.flush()
    s.commit()  # the worker must be able to read the source/run before Redis delivers it
    try:
        sent = enqueue(kind, run.id)
    except Exception as e:
        logger.exception("Could not queue %s run %s", kind, run.id)
        finish_run(run, f"queue unavailable: {e}")
        s.commit()  # retain the failure even when the request returns 503
        raise QueueUnavailableError(
            "the job queue is not reachable: start Redis with `docker compose up -d redis`"
        ) from e
    if sent:  # lets the worker notice a message that never arrives (see services/jobs.py)
        run.params = {**run.params, "message": sent, "sends": 1}
    logger.info("Queued %s run %s for %s", kind, run.id, src.file_name)
    return run


def require_source_permission(src: Source) -> None:
    """Processing requires an unexpired approval; historical pending media is not auto-approved."""
    from datetime import date

    if src.rights_status != "approved" or (
        src.rights_expiry and src.rights_expiry < date.today().isoformat()
    ):
        raise UserError("Approve the recording's unexpired rights before processing")


def start_scan(s: Session, tenant: Tenant, source_id: int, user: User | None, enqueue: Enqueue) -> Run:
    """Queue a scan: score the recording once and list the moments worth a listen."""
    require_writer(user)
    src = get_source(s, tenant, source_id)
    require_source_permission(src)
    if not src.path or not local_media(src.path).is_file():
        raise ClipNotFoundError(f"the audio of {src.file_name} is not on this machine")
    cat = default_category()
    params = {"category": cat.name, "threshold": cat.threshold, "by": user.handle if user else None}
    return _queue(s, src, SCAN, params, enqueue)


def to_build(s: Session, src: Source, category: str) -> list[Moment]:
    """Yes-answered moments that no current clip was cut from yet."""
    rows = list_moments(s, _tenant_of(s, src), src.id, category)
    return [r.moment for r in rows if r.moment.decision == ACCEPTED and not r.clip_ids]


def _tenant_of(s: Session, src: Source) -> Tenant:
    project = s.get(Project, src.project_id)
    assert project is not None
    t = s.get(Tenant, project.tenant_id)
    assert t is not None
    return t


def start_build(s: Session, tenant: Tenant, source_id: int, user: User | None, enqueue: Enqueue) -> Run:
    """Queue a build of clips from the yes answers that have no clip yet."""
    require_writer(user)
    src = get_source(s, tenant, source_id)
    require_source_permission(src)
    if not src.path or not local_media(src.path).is_file():
        raise ClipNotFoundError(f"the audio of {src.file_name} is not on this machine")
    cat = default_category().name
    todo = to_build(s, src, cat)
    if not todo:
        raise NothingToBuildError("no new yes answers to build clips from")
    params = {
        "category": cat,
        "moments": [_build_at(m) for m in todo],
        "by": user.handle if user else None,
    }
    return _queue(s, src, BUILD, params, enqueue)


def _build_at(m: Moment) -> float:
    """The time handed to the build for a moment. The build looks for the laughter peak from 1.5 s
    before to 2.5 s after it, and files the clip under the moment whose anchor is that time; so
    the anchor itself is used whenever the peak is in reach (it nearly always is)."""
    if _peak_ms(m) - m.anchor_ms <= 2000:
        return m.anchor_ms / 1000
    return round(_peak_ms(m) / 1000 - 0.5, 2)


@contextmanager
def _job(run_id: int, kind: str) -> Iterator[tuple[Run, Source, Callable[[str, int | None], None]]]:
    """Mark a queued run as running, give the job a progress reporter, and record how it ended."""
    with session_scope() as s:
        run = s.get(Run, run_id)
        if run is None or run.kind != kind:
            raise LookupError(f"no {kind} run {run_id}")
        # cancelled before the worker got to it: the job stops at its first step
        cancelled: list[str] = [] if run.status in (QUEUED, RUNNING) else [run.error or "cancelled"]
        if not cancelled:
            run.status = RUNNING
            run.progress = {"step": "starting", "pct": 0}
        src = s.get(Source, run.source_id)
        assert src is not None
        s.expunge_all()
    last = [0.0]
    steps = Tracker(kind)  # every step of the job, timed (services/steps.py)
    # a timestamped line for each stage the job enters, kept on the run after it ends
    log: list[dict[str, str]] = []

    def note(text: str) -> None:
        if len(log) < LOG_LINES:
            log.append({"at": _now().isoformat(), "text": text})

    note(f"Started {_JOB_NAMES.get(kind, kind)} of {src.file_name}")
    shown: dict[str, Any] = {"step": "starting", "pct": 0, "stages": steps.out(), "log": log}

    def keep_steps(end: str) -> None:  # the steps' times stay on the run after it ends, however it ends
        steps.finish()
        note(end)
        with session_scope() as s2:
            r = s2.get(Run, run_id)
            if r is not None:
                r.progress = {**(r.progress or {}), "stages": steps.out(), "log": log}

    stop = threading.Event()
    # every line the job logs says which run and recording it is about, and how long each stage took
    ctx = bind_context(run=run_id, source=src.seq, job=_JOB_NAMES.get(kind, kind))
    t0 = stage_t0 = time.perf_counter()
    stage = [""]
    logger.info("%s of %s started (run %s)", _JOB_NAMES.get(kind, kind), src.file_name, run_id)

    def log_step(step: str, pct: int | None) -> None:
        nonlocal stage_t0
        # a stage is the step's words without its counts ("transcribing and cutting: 5 of 1220")
        name = re.split(r"[:(\d]", step, maxsplit=1)[0].strip()
        if name != stage[0]:
            if stage[0]:
                logger.info("stage %r took %.1f s", stage[0], time.perf_counter() - stage_t0)
            stage[0], stage_t0 = name, time.perf_counter()
            logger.info("%s%s", step, f" ({pct}%)" if pct is not None else "")
            note(step[:1].upper() + step[1:])
        else:
            logger.debug("%s%s", step, f" ({pct}%)" if pct is not None else "")

    def stamp() -> None:
        with session_scope() as s2:
            r = s2.get(Run, run_id)
            if r is not None and r.status == RUNNING:
                r.progress = {**shown, "at": _now().isoformat()}
            elif r is not None and not cancelled:  # someone pressed Cancel (see jobs.cancel)
                cancelled.append(r.error or "cancelled")

    def report(step: str, pct: int | None = None, force: bool = False) -> None:
        if cancelled:  # stop at the next step; the work done so far is kept
            raise JobCancelledError(cancelled[0])
        log_step(step, pct)
        before = steps.at
        steps.see(step)
        if pct is None and kind == BUILD:
            pct = build_pct(step)
        shown.update(step=step, pct=pct, stages=steps.out())
        if not force and steps.at == before and time.monotonic() - last[0] < 1.0:
            return
        last[0] = time.monotonic()
        stamp()
        if cancelled:
            raise JobCancelledError(cancelled[0])

    def heartbeat() -> None:  # proves the job is alive, even inside one long step
        while not stop.wait(HEARTBEAT_S):
            try:
                stamp()
            except Exception:  # a missed beat is not worth failing the job over
                logger.debug("heartbeat of run %s failed", run_id, exc_info=True)

    if not cancelled:
        stamp()
    beating = threading.Thread(target=heartbeat, name=f"run-{run_id}-heartbeat", daemon=True)
    beating.start()
    try:

        def reporter(step: str, pct: int | None = None) -> None:
            report(step, pct)

        require_source_permission(src)
        yield run, src, reporter
    except JobCancelledError as e:
        logger.info("%s run %s %s after %.0f s", kind, run_id, e, time.perf_counter() - t0)
        stop.set()
        keep_steps(f"Stopped: {e}")
        reset_context(ctx)
        return
    except Exception as e:
        logger.exception("%s run %s failed after %.0f s", kind, run_id, time.perf_counter() - t0)
        stop.set()
        keep_steps(f"Failed: {str(e)[:300]}")
        with session_scope() as s2:
            r = s2.get(Run, run_id)
            if r is not None and r.status == RUNNING:  # a cancelled run keeps its own reason
                finish_run(r, str(e)[:2000])
        reset_context(ctx)
        raise
    stop.set()
    with session_scope() as s2:
        r = s2.get(Run, run_id)
        if r is not None:
            steps.finish()
            note(f"Done in {(time.perf_counter() - t0) / 60:.1f} min")
            r.progress = {"step": "done", "pct": 100, "stages": steps.out(), "log": log}
            if r.status == RUNNING:
                finish_run(r)
    if stage[0]:
        logger.info("stage %r took %.1f s", stage[0], time.perf_counter() - stage_t0)
    logger.info("%s done in %.1f min", _JOB_NAMES.get(kind, kind), (time.perf_counter() - t0) / 60)
    reset_context(ctx)


LOG_LINES = 300  # a run's timestamped log stops growing here


def run_scan(run_id: int) -> None:
    """Worker side of a scan: score the audio (cached per recording), then add candidates."""
    with _job(run_id, SCAN) as (run, src, report):
        cat_name = str(run.params.get("category"))
        cat = next(c for c in event_categories() if c.name == cat_name)
        probs = _scores(src, report)
        regions = _pick(probs[cat.name], float(run.params.get("threshold", cat.threshold)), cat.min_length)
        report("saving candidates", 99)
        with session_scope() as s:
            n = add_candidates(s, src.id, cat.name, regions, probs, run_id)
            r = s.get(Run, run_id)
            if r is not None:
                r.params = {**r.params, "added": n, "found": len(regions)}
        logger.info("Scan of %s: %d candidates, %d new", src.file_name, len(regions), n)
    auto_build(src.id, cat_name, float(run.params.get("threshold", cat.threshold)))


def auto_accept(s: Session, source_id: int, category: str, threshold: float) -> int:
    """Unanswered moments the detector heard above its threshold count as Yes: a person still
    listens to each clip in Review, so asking first as well would be the same question twice.
    Quieter moments stay unanswered, for anyone who wants to go looking. Returns moments accepted."""
    n = 0
    for m in s.scalars(
        select(Moment).where(
            Moment.source_id == source_id,
            Moment.category == category,
            Moment.decision == PENDING,
            Moment.origin == "auto",
            Moment.score >= threshold,
        )
    ):
        m.decision, m.decided_by, m.decided_at = ACCEPTED, "auto", _now()
        m.decision_reason = f"detector score {m.score:.2f} is at or above the threshold {threshold:.2f}"
        n += 1
    s.flush()
    return n


def auto_build(source_id: int, category: str, threshold: float, enqueue: Enqueue | None = None) -> Run | None:
    """After a scan: accept the clear moments and queue a build for them, so an upload turns into
    clips to review without anyone pressing a button. Never fails the scan."""
    if enqueue is None:
        from ..worker.tasks import enqueue as send

        enqueue = send
    try:
        with session_scope() as s:
            src = s.get(Source, source_id)
            assert src is not None
            n = auto_accept(s, source_id, category, threshold)
            if not to_build(s, src, category):
                return None
            run = start_build(s, _tenant_of(s, src), source_id, None, enqueue)
            logger.info("%s: %d moments accepted by score; building clips (run %d)", src.file_name, n, run.id)
            return run
    except (JobAlreadyRunningError, QueueUnavailableError, NothingToBuildError) as e:
        logger.warning("No automatic build for source %d: %s", source_id, e)
        return None


def _pick(prob: np.ndarray, threshold: float, min_length: float) -> list[dict[str, Any]]:
    from ..pipeline.detect import candidates

    return candidates(prob, threshold, min_length)


def _scores(src: Source, report: Callable[[str, int | None], None]) -> dict[str, np.ndarray]:
    """Frame scores per category (plus music and crowd), from the cache or the model."""
    import soundfile as sf

    d = cache_dir(src)
    names = [c.name for c in event_categories()] + ["music", "crowd"]
    if all((d / f"{n}.npy").is_file() for n in names) and (d / "audio16k.wav").is_file():
        report("using cached scores", 90)
        return {n: np.load(d / f"{n}.npy") for n in names}
    from ..pipeline.audio import load_audio, pick_device, resample
    from ..pipeline.detect import SED_CHUNK_S, SoundDetector

    report("reading the audio", 2)
    assert src.path
    y, sr = load_audio(local_media(src.path))
    d.mkdir(parents=True, exist_ok=True)
    sf.write(d / "audio16k.wav", resample(y, sr, SNIPPET_SR), SNIPPET_SR, subtype="PCM_16")
    report("loading the sound model", 5)
    det = SoundDetector(pick_device("auto"))
    minutes = len(y) / sr / 60

    def progress(k: int, n: int) -> None:
        done = min(minutes, k * SED_CHUNK_S / 60)
        report(f"listening for laughter: {done:.0f} of {minutes:.0f} min", 5 + round(90 * k / max(1, n)))

    probs = det.frame_probs(y, sr, progress)
    for n, p in probs.items():
        np.save(d / f"{n}.npy", p.astype(np.float32))
    return probs


def add_candidates(
    s: Session,
    source_id: int,
    category: str,
    regions: list[dict[str, Any]],
    probs: dict[str, np.ndarray],
    run_id: int | None,
) -> int:
    """Candidates as pending moments. One near a known moment (marked, answered or found before)
    is the same laugh and is skipped, so answers are never lost or asked twice."""
    from ..pipeline.detect import SED_FPS

    known = [
        _peak_ms(m)
        for m in s.scalars(select(Moment).where(Moment.source_id == source_id, Moment.category == category))
    ]
    n = 0
    for r in regions:
        f0, f1 = int(r["start"] * SED_FPS), max(int(r["start"] * SED_FPS) + 1, int(r["end"] * SED_FPS))
        seg = probs[category][f0:f1]
        peak_ms = round((f0 + int(np.argmax(seg))) / SED_FPS * 1000) if len(seg) else round(r["start"] * 1000)
        if any(abs(peak_ms - k) < NEAR_MS for k in known):
            continue
        s.add(
            Moment(
                source_id=source_id,
                category=category,
                anchor_ms=round(r["start"] * 1000),
                start_ms=round(r["start"] * 1000),
                end_ms=round(r["end"] * 1000),
                peak_ms=peak_ms,
                score=float(r["peak"]),
                origin="auto",
                decision=PENDING,
                run_id=run_id,
                music=float(probs["music"][f0:f1].mean()) if "music" in probs and f1 > f0 else None,
                crowd=float(probs["crowd"][f0:f1].mean()) if "crowd" in probs and f1 > f0 else None,
            )
        )
        known.append(peak_ms)
        n += 1
    s.flush()
    return n


class _StepHandler(logging.Handler):
    """Turns the pipeline's "step: ..." log lines into run progress."""

    def __init__(self, report: Callable[[str, int | None], None]) -> None:
        super().__init__(logging.INFO)
        self.report = report

    def emit(self, record: logging.LogRecord) -> None:
        msg = record.getMessage()
        if msg.startswith("step: "):
            self.report(msg[6:], None)


def run_build(run_id: int) -> None:
    """Worker side of a build: speakers, transcription and cutting for the yes answers, through
    the same code path as `emotion-clips build --at ...`, recorded under this run."""
    from ..cli import build_main

    with _job(run_id, BUILD) as (run, src, report):
        with session_scope() as s:
            project = s.get(Project, src.project_id)
            assert project is not None
            tenant = s.get(Tenant, project.tenant_id)
            assert tenant is not None
            project_name, tenant_slug = project.name, tenant.slug
            n_speakers = len(s.get_one(Source, src.id).upload_speakers) or None
        at = ",".join(f"{float(t):.2f}" for t in run.params.get("moments", []))
        argv = [
            "--input", str(local_media(src.path)) if src.path else "",
            "--at", at,
            "--out", str(get_settings().data / "build"),
            "--project", project_name,
            "--tenant", tenant_slug,
            "--run-id", str(run_id),
            "--permission",
            "--saved-scores", str(cache_dir(src)),
        ]  # fmt: skip
        if run.params.get("by"):
            argv += ["--reviewer", str(run.params["by"])]
        from .analysis import turns_file

        analysed = turns_file(src, n_speakers)
        if analysed.is_file():  # who speaks was worked out by an analysis: not again
            argv += ["--saved-turns", str(analysed)]
        handler = _StepHandler(report)
        root = logging.getLogger("emotion_clips")
        root.addHandler(handler)
        try:
            report("starting the build", 1)
            build_main(argv)
        finally:
            root.removeHandler(handler)
        with session_scope() as s:
            r = s.get(Run, run_id)
            if r is not None and r.status == "failed":
                raise RuntimeError(r.error or "build failed")
            project = s.get(Project, src.project_id)
            if project is not None and project.auto_approve:
                from ..dataset.auto import auto_approve_clips

                report("approving the new clips automatically", 99)
                clips = s.scalars(select(Clip).where(Clip.source_id == src.id, Clip.is_current)).all()
                auto_approve_clips(s, list(clips), project.tenant_id)


def source_progress(s: Session, source_ids: list[int]) -> dict[int, dict[str, Any]]:
    """For the library: per recording, its latest app job (scan, build or split) and what it has
    produced so far (moments, unanswered ones, current clips). A few grouped queries for all."""
    if not source_ids:
        return {}
    ids = list(source_ids)
    jobs = APP_JOBS
    latest: dict[int, int] = dict(
        s.execute(  # type: ignore[arg-type]
            select(Run.source_id, func.max(Run.id))
            .where(Run.source_id.in_(ids), Run.kind.in_(jobs), Run.progress.is_not(None))
            .group_by(Run.source_id)
        ).all()
    )
    runs = {r.source_id: r for r in s.scalars(select(Run).where(Run.id.in_(list(latest.values()))))}
    done: dict[int, list[str]] = {}
    for sid, kind in s.execute(
        select(Run.source_id, Run.kind)
        .where(Run.source_id.in_(ids), Run.kind.in_(jobs), Run.status == "done")
        .distinct()
    ):
        if sid is not None:
            done.setdefault(sid, []).append(kind)
    moments: dict[int, int] = dict(
        s.execute(
            select(Moment.source_id, func.count()).where(Moment.source_id.in_(ids)).group_by(Moment.source_id)
        ).all()
    )
    unanswered: dict[int, int] = dict(
        s.execute(
            select(Moment.source_id, func.count())
            .where(Moment.source_id.in_(ids), Moment.decision == PENDING)
            .group_by(Moment.source_id)
        ).all()
    )
    clips: dict[int, int] = dict(
        s.execute(
            select(Clip.source_id, func.count())
            .where(Clip.source_id.in_(ids), Clip.is_current)
            .group_by(Clip.source_id)
        ).all()
    )
    out: dict[int, dict[str, Any]] = {}
    for sid in ids:
        run = runs.get(sid)
        p = (run.progress or {}) if run else {}
        made = {
            "moments": moments.get(sid, 0),
            "unanswered": unanswered.get(sid, 0),
            "clips": clips.get(sid, 0),
        }
        out[sid] = {
            # clips from the command line (no app job) still count as processed
            "state": run.status if run else ("done" if made["clips"] or made["moments"] else "new"),
            "job": run.kind if run else None,
            "pct": p.get("pct") if run and run.status == RUNNING else None,
            "step": p.get("step") if run and run.status == RUNNING else None,
            "error": run.error if run else None,
            "finished_at": run.finished_at if run else None,
            "done": sorted(done.get(sid, []), key=jobs.index),
            **made,
        }
    return out
