"""Routes for reviewing clips: the queue, one clip, its audio, and review edits.

No login yet: a request acts as the user named in the X-User-Handle header, else the tenant's
owner. Viewers can read but not write."""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Literal

from fastapi import APIRouter, Header, Query
from fastapi.responses import FileResponse

from ..dataset import review as rv
from ..db.models import Clip, User
from ..db.repo import get_tenant
from ..services import clips as svc
from .deps import SessionDep
from .schemas import (
    ClipDetail,
    ClipPage,
    ClipSummary,
    QualityEdit,
    ReviewEdit,
    RightsEdit,
    SpanIn,
    SpansEdit,
    SpeakerEdit,
    TranscriptEdit,
    UserOut,
)

router = APIRouter(prefix="/api/v1", tags=["review"])

UserHandle = Annotated[str | None, Header(alias="X-User-Handle")]
# a review status, or "to_review": draft and needs_correction together (what still needs a listener)
Status = Literal["to_review", "draft", "needs_correction", "approved", "rejected"]
DRAFT_PREVIEW = 120


def _filter(project: str | None, status: Status | None, has_suggestion: bool | None) -> svc.QueueFilter:
    return svc.QueueFilter(project=project, status=status, has_suggestion=has_suggestion)


def _summary(c: Clip) -> ClipSummary:
    text = c.draft_text or ""
    return ClipSummary.model_validate(
        {
            "id": c.id,
            "display_number": c.display_number,
            "source_file": c.source.file_name,
            "start_s": c.start_s,
            "end_s": c.end_s,
            "duration_s": c.duration_s,
            "review_status": c.review_status,
            "training_eligible": c.training_eligible,
            "suggestions": len(c.machine_suggestions or []),
            "reviewed_spans": len(c.spans),
            "draft_text": text if len(text) <= DRAFT_PREVIEW else text[:DRAFT_PREVIEW] + "…",
            "proposed_speaker": c.speaker,
        },
        from_attributes=True,
    )


@router.get("/users", response_model=list[UserOut])
def list_users(s: SessionDep, tenant: str | None = None) -> list[UserOut]:
    """Active users of the tenant, for the "Reviewing as" picker."""
    return [UserOut.model_validate(u) for u in svc.list_users(s, get_tenant(s, tenant))]


@router.get("/clips", response_model=ClipPage)
def list_clips(
    s: SessionDep,
    tenant: str | None = None,
    project: str | None = None,
    status: Status | None = None,
    has_suggestion: bool | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ClipPage:
    """The review queue: clips in project, recording and clip order."""
    clips = svc.queue(s, get_tenant(s, tenant), _filter(project, status, has_suggestion))
    return ClipPage(total=len(clips), items=[_summary(c) for c in clips[offset : offset + limit]])


def _detail(s: SessionDep, tenant: str | None, clip: Clip, f: svc.QueueFilter | None = None) -> ClipDetail:
    t = get_tenant(s, tenant)
    return ClipDetail.model_validate(svc.detail(s, t, clip, f or svc.QueueFilter()), from_attributes=True)


@router.get("/clips/{clip_id}", response_model=ClipDetail)
def get_clip(
    clip_id: int,
    s: SessionDep,
    tenant: str | None = None,
    project: str | None = None,
    status: Status | None = None,
    has_suggestion: bool | None = None,
) -> ClipDetail:
    """One clip with its record, speakers, eligibility gates, revisions and queue neighbours
    (under the same filter as the queue it was opened from)."""
    clip = svc.get_clip(s, get_tenant(s, tenant), clip_id)
    return _detail(s, tenant, clip, _filter(project, status, has_suggestion))


@router.get("/clips/{clip_id}/audio", response_class=FileResponse)
def clip_audio(
    clip_id: int, s: SessionDep, tenant: str | None = None, kind: Literal["wav", "archive"] = "wav"
) -> FileResponse:
    """The clip's derived 24 kHz WAV or its archive FLAC (supports Range requests for seeking)."""
    clip = svc.get_clip(s, get_tenant(s, tenant), clip_id)
    path = svc.audio_path(clip, kind)
    media = "audio/wav" if kind == "wav" else "audio/flac"
    return FileResponse(path, media_type=media, filename=f"{clip.display_number}-{kind}{path.suffix}")


def _edit(
    s: SessionDep,
    tenant: str | None,
    handle: str | None,
    clip_id: int,
    revision: int,
    apply: Callable[[Clip, User | None], Clip],
) -> ClipDetail:
    t = get_tenant(s, tenant)
    clip = svc.get_clip(s, t, clip_id)
    user = svc.resolve_user(s, t, handle)
    svc.edit(s, clip, user, revision, apply)
    return _detail(s, tenant, clip)


@router.put("/clips/{clip_id}/spans", response_model=ClipDetail)
def put_spans(
    clip_id: int, body: SpansEdit, s: SessionDep, x_user: UserHandle = None, tenant: str | None = None
) -> ClipDetail:
    """Replace the reviewed delivery spans (non-overlapping, inside the clip)."""

    def span(x: SpanIn) -> rv.Span:
        return rv.Span(x.label, x.start_s, x.end_s, x.intensity, x.notes)

    return _edit(
        s,
        tenant,
        x_user,
        clip_id,
        body.revision,
        lambda c, u: rv.set_spans(s, c, [span(x) for x in body.spans], u),
    )


@router.put("/clips/{clip_id}/transcript", response_model=ClipDetail)
def put_transcript(
    clip_id: int, body: TranscriptEdit, s: SessionDep, x_user: UserHandle = None, tenant: str | None = None
) -> ClipDetail:
    """Set the reviewed verbatim text and, optionally, the verified languages."""
    langs: list[str] | None = list(body.languages) if body.languages is not None else None
    return _edit(
        s,
        tenant,
        x_user,
        clip_id,
        body.revision,
        lambda c, u: rv.set_transcript(s, c, u, body.verbatim, langs),
    )


@router.put("/clips/{clip_id}/speaker", response_model=ClipDetail)
def put_speaker(
    clip_id: int, body: SpeakerEdit, s: SessionDep, x_user: UserHandle = None, tenant: str | None = None
) -> ClipDetail:
    """Confirm the speaker (a speaker of the clip's project)."""

    def apply(c: Clip, u: User | None) -> Clip:
        svc.check_speaker(s, c, body.speaker_id)
        return rv.confirm_speaker(s, c, u, body.speaker_id)

    return _edit(s, tenant, x_user, clip_id, body.revision, apply)


@router.put("/clips/{clip_id}/quality", response_model=ClipDetail)
def put_quality(
    clip_id: int, body: QualityEdit, s: SessionDep, x_user: UserHandle = None, tenant: str | None = None
) -> ClipDetail:
    """Set the listening checks present in the body (true, false, or null for "not checked")."""
    checks = body.model_dump(exclude_unset=True, exclude={"revision"})
    return _edit(s, tenant, x_user, clip_id, body.revision, lambda c, u: rv.set_quality(s, c, u, **checks))


@router.put("/clips/{clip_id}/rights", response_model=ClipDetail)
def put_rights(
    clip_id: int, body: RightsEdit, s: SessionDep, x_user: UserHandle = None, tenant: str | None = None
) -> ClipDetail:
    """Rights status, evidence reference, permitted scope and expiry."""
    expiry = body.expiry.isoformat() if body.expiry else None
    return _edit(
        s,
        tenant,
        x_user,
        clip_id,
        body.revision,
        lambda c, u: rv.set_rights(s, c, u, body.status, body.evidence_ref, body.permitted_scope, expiry),
    )


@router.put("/clips/{clip_id}/review", response_model=ClipDetail)
def put_review(
    clip_id: int, body: ReviewEdit, s: SessionDep, x_user: UserHandle = None, tenant: str | None = None
) -> ClipDetail:
    """Record a review decision (as the first or the second listener) and the split."""
    reasons = [r.strip() for r in body.reasons if r.strip()]
    return _edit(
        s,
        tenant,
        x_user,
        clip_id,
        body.revision,
        lambda c, u: rv.set_review(s, c, u, body.status, reasons, body.second, body.split),
    )
