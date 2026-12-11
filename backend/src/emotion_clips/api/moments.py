"""Routes for a recording's candidate moments: list, answer, listen, and the scan and build jobs."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Response
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.errors import UserError
from ..core.settings import get_settings
from ..db.models import Clip, Run, Tenant, User
from ..services import moments as svc
from ..services.clips import require_writer
from ..services.moments import ANALYSE, SPLIT, QueueUnavailableError
from ..services.steps import Tracker
from . import auth
from .deps import SessionDep
from .schemas import (
    DecisionEdit,
    MomentClip,
    MomentOut,
    MomentsPage,
    ProcessRequest,
    ProcessResult,
    RunLogLine,
    RunOut,
    RunStage,
    SourceOut,
    SourceRuns,
)

router = APIRouter(prefix="/api/v1", tags=["moments"])

UserHandle = Annotated[str | None, Header(alias="X-User-Handle")]


def get_enqueue() -> svc.Enqueue:
    """Sends a queued run to the worker (tests replace this)."""

    def send(kind: str, run_id: int) -> str | None:
        from ..worker.tasks import enqueue

        return enqueue(kind, run_id)

    return send


EnqueueDep = Annotated[svc.Enqueue, Depends(get_enqueue)]


def run_out(r: Run) -> RunOut:
    p = r.progress or {}
    return RunOut(
        id=r.id,
        kind=r.kind,
        status=r.status,
        step=p.get("step"),
        pct=p.get("pct"),
        error=r.error,
        started_at=r.started_at,
        finished_at=r.finished_at,
        found=r.params.get("found"),
        added=r.params.get("added"),
        # a queued job lists the steps ahead of it too
        stages=[RunStage(**x) for x in p.get("stages") or Tracker(r.kind).out()],
        source_id=r.source_id,
        log=[RunLogLine(**x) for x in p.get("log") or []],
        where=(
            "here"
            if (r.params or {}).get("where") != "gpu"
            else "cpu"
            if (r.params or {}).get("machine") == "cpu"
            else "gpu"
        ),
    )


@router.get("/sources/{source_id}/moments", response_model=MomentsPage)
def list_moments(source_id: int, s: SessionDep, tenant: str | None = None) -> MomentsPage:
    """Candidate moments of a recording in time order, with their answers and clips."""
    t = auth.tenant(s, tenant)
    src = svc.get_source(s, t, source_id)
    cat = svc.default_category()
    rows = svc.list_moments(s, t, source_id, cat.name)
    linked = {i for r in rows for i in r.clip_ids}
    clips = {c.id: c for c in s.scalars(select(Clip).where(Clip.id.in_(linked)))} if linked else {}
    moments = [
        MomentOut(
            id=m.id,
            at_s=(m.peak_ms if m.peak_ms is not None else m.anchor_ms) / 1000,
            start_s=m.start_ms / 1000,
            end_s=max(m.end_ms, m.start_ms) / 1000,
            score=m.score,
            below_threshold=m.score < cat.threshold,
            origin=m.origin,
            decision=m.decision,
            decided_by=m.decided_by if m.decided_by in ("auto", "human") else None,
            reviewer=m.reviewer,
            music=m.music,
            crowd=m.crowd,
            clips=[
                MomentClip(id=c.id, display_number=c.display_number, review_status=c.review_status)
                for c in (clips[i] for i in r.clip_ids if i in clips)
            ],
        )
        for r in rows
        for m in [r.moment]
    ]
    # who laughs: a suggestion from the saved analysis, worked out when asked (never stored)
    from ..services.analysis import is_analysed, saved_turns, voices, who_laughed

    turns = saved_turns(src)
    if turns:
        for m, who in zip(moments, who_laughed(turns, [(m.start_s, m.end_s) for m in moments]), strict=True):
            m.voice, m.voice_confidence, m.voice_ambiguous = who["voice"], who["confidence"], who["ambiguous"]
    return MomentsPage(
        analysed=is_analysed(src),
        voices=len(voices(turns)) if turns else None,
        source=SourceOut.model_validate(src),
        category=cat.name,
        threshold=cat.threshold,
        moments=moments,
        to_build=sum(1 for x in moments if x.decision == "accepted" and not x.clips),
        runs=[run_out(r) for r in svc.latest_runs(s, src)],
    )


@router.put("/moments/{moment_id}", response_model=MomentOut)
def decide(
    moment_id: int, body: DecisionEdit, s: SessionDep, x_user: UserHandle = None, tenant: str | None = None
) -> MomentOut:
    """Answer a moment: accepted (it is laughter), rejected (it is not) or pending (undo)."""
    t = auth.tenant(s, tenant)
    m = svc.get_moment(s, t, moment_id)
    user = auth.user(s, t, x_user)
    svc.decide(s, m, user, body.decision)
    page = list_moments(m.source_id, s, tenant)
    found = next((x for x in page.moments if x.id == m.id), None)
    assert found is not None
    return found


@router.get("/moments/{moment_id}/audio", response_class=Response)
def moment_audio(moment_id: int, s: SessionDep, tenant: str | None = None) -> Response:
    """The moment with a few seconds of context, as a 16 kHz WAV."""
    t = auth.tenant(s, tenant)
    m = svc.get_moment(s, t, moment_id)
    if get_settings().media_storage == "gcs":
        return RedirectResponse(svc.snippet_playback(s, m), headers={"Cache-Control": "no-store"})
    return Response(svc.snippet_wav(s, m), media_type="audio/wav", headers={"Cache-Control": "max-age=3600"})


@router.post("/runs/{run_id}/cancel", response_model=RunOut)
def cancel_run(run_id: int, s: SessionDep, x_user: UserHandle = None, tenant: str | None = None) -> RunOut:
    """Stop a queued or running job (a running one stops at its next step; saved work stays)."""
    from ..services.jobs import cancel

    t = auth.tenant(s, tenant)
    return run_out(cancel(s, t, auth.user(s, t, x_user), run_id))


@router.post("/runs/{run_id}/retry", response_model=RunOut, status_code=202)
def retry_run(
    run_id: int, s: SessionDep, enqueue: EnqueueDep, x_user: UserHandle = None, tenant: str | None = None
) -> RunOut:
    """Start a failed or cancelled job again with the same settings."""
    from ..services.jobs import retry

    t = auth.tenant(s, tenant)
    return run_out(retry(s, t, auth.user(s, t, x_user), run_id, enqueue))


@router.get("/runs", response_model=list[SourceRuns])
def list_runs(
    s: SessionDep,
    source: Annotated[list[int], Query(max_length=100)],
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
    tenant: str | None = None,
) -> list[SourceRuns]:
    """The jobs of some recordings, newest first, with each step's times and a timestamped log."""
    from ..services.jobs import queue_positions

    t = auth.tenant(s, tenant)
    out = []
    for source_id in dict.fromkeys(source):
        src = svc.get_source(s, t, source_id)  # same team, else "not found"
        runs = list(
            s.scalars(
                select(Run)
                .where(Run.source_id == src.id, Run.kind.in_(svc.APP_JOBS))
                .order_by(Run.id.desc())
                .limit(limit)
            )
        )
        out.append(SourceRuns(source_id=src.id, file_name=src.file_name, runs=[run_out(r) for r in runs]))
    ahead = queue_positions(s)
    for item in out:
        for r in item.runs:
            r.ahead = ahead.get(r.id)
    return out


@router.post("/sources/process", response_model=list[ProcessResult], status_code=202)
def process_sources(
    body: ProcessRequest,
    s: SessionDep,
    enqueue: EnqueueDep,
    x_user: UserHandle = None,
    tenant: str | None = None,
) -> list[ProcessResult]:
    """Queue the same job for many recordings; each that can't be queued says why."""
    from ..services.split import start_split as queue_split

    t = auth.tenant(s, tenant)
    user = require_writer(auth.user(s, t, x_user))
    from ..services.analysis import start_analysis

    start = {"find": svc.start_scan, "split": queue_split, "analyse": start_analysis}[body.job]
    if body.where in ("gpu", "cpu"):
        if body.job == "find":
            raise UserError("Find laughs runs on this Mac (it takes seconds once the audio is analysed)")
        machine = body.where
        from ..services.remote_library import start_remote

        kind = {"analyse": ANALYSE, "split": SPLIT}[body.job]

        def on_gpu(s_: Session, t_: Tenant, source_id: int, user_: User | None, _enqueue: object) -> Run:
            run = start_remote(s_, t_, source_id, user_, kind, machine=machine)
            s_.commit()
            return run

        start = on_gpu  # type: ignore[assignment]
    out = []
    for source_id in dict.fromkeys(body.source_ids):
        try:  # each queued job is committed on its own (services/moments._queue)
            out.append(ProcessResult(source_id=source_id, run=run_out(start(s, t, source_id, user, enqueue))))
        except QueueUnavailableError:
            raise
        except (UserError, LookupError) as e:  # already running, no audio, no rights, not found
            s.rollback()
            out.append(ProcessResult(source_id=source_id, error=str(e)))
    return out


@router.post("/sources/{source_id}/analyse", response_model=RunOut, status_code=202)
def start_analysis(
    source_id: int, s: SessionDep, enqueue: EnqueueDep, x_user: UserHandle = None, tenant: str | None = None
) -> RunOut:
    """Queue the analysis of a recording: who speaks when across all of it, and the sound scores.
    Saved once; finding laughs, building clips and splitting by speaker reuse it."""
    from ..services.analysis import start_analysis as queue_analysis

    t = auth.tenant(s, tenant)
    user = auth.user(s, t, x_user)
    return run_out(queue_analysis(s, t, source_id, user, enqueue))


@router.post("/sources/{source_id}/scan", response_model=RunOut, status_code=202)
def start_scan(
    source_id: int, s: SessionDep, enqueue: EnqueueDep, x_user: UserHandle = None, tenant: str | None = None
) -> RunOut:
    """Queue a scan of the recording for candidate moments (scores are cached per recording)."""
    t = auth.tenant(s, tenant)
    user = auth.user(s, t, x_user)
    return run_out(svc.start_scan(s, t, source_id, user, enqueue))


@router.post("/sources/{source_id}/build", response_model=RunOut, status_code=202)
def start_build(
    source_id: int, s: SessionDep, enqueue: EnqueueDep, x_user: UserHandle = None, tenant: str | None = None
) -> RunOut:
    """Queue a build of clips from the yes answers that have no clip yet."""
    t = auth.tenant(s, tenant)
    user = auth.user(s, t, x_user)
    return run_out(svc.start_build(s, t, source_id, user, enqueue))


@router.post("/sources/{source_id}/split", response_model=RunOut, status_code=202)
def start_split(
    source_id: int, s: SessionDep, enqueue: EnqueueDep, x_user: UserHandle = None, tenant: str | None = None
) -> RunOut:
    """Queue a speaker split: every solo stretch of speech becomes a clip of one voice, with its
    laughing and smiling suggested (approved automatically if the project says so)."""
    from ..services.split import start_split as queue_split

    t = auth.tenant(s, tenant)
    user = auth.user(s, t, x_user)
    return run_out(queue_split(s, t, source_id, user, enqueue))
