"""Routes for reviewing clips: the queue, one clip, its audio, and review edits.

No login yet: a request acts as the user named in the X-User-Handle header, else the tenant's
owner. Viewers can read but not write."""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import APIRouter, Header, Query
from fastapi.responses import FileResponse, RedirectResponse, Response

from ..dataset import review as rv
from ..db.models import Clip, User
from ..services import clips as svc
from . import auth
from .deps import SessionDep
from .schemas import (
    ApproveEdit,
    ClipAudioLink,
    ClipDetail,
    ClipPage,
    ClipSummary,
    QualityEdit,
    RecordingRightsEdit,
    ReviewEdit,
    RightsEdit,
    RightsResult,
    SpanIn,
    SpansEdit,
    SpeakerEdit,
    TranscriptEdit,
    UserOut,
)

router = APIRouter(prefix="/api/v1", tags=["review"])

UserHandle = Annotated[str | None, Header(alias="X-User-Handle")]
# a review status, or a queue: "to_review" (draft and needs_correction: needs a first listener) or
# "second_listen" (approved with an expressive span, waiting for a different second listener)
# "spot_check" (approved by the machine, picked for a person to listen to)
Status = Literal[
    "to_review", "second_listen", "spot_check", "draft", "needs_correction", "approved", "rejected"
]
DRAFT_PREVIEW = 120


def _filter(
    project: str | None, status: Status | None, has_suggestion: bool | None, **more: object
) -> svc.QueueFilter:
    return svc.QueueFilter(project=project, status=status, has_suggestion=has_suggestion, **more)  # type: ignore[arg-type]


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
            "speaker_confirmed": c.speaker_status == "confirmed",
            "source_id": c.source_id,
            "verbatim_text": c.verbatim_text,
        },
        from_attributes=True,
    )


@router.get("/users", response_model=list[UserOut])
def list_users(s: SessionDep, tenant: str | None = None) -> list[UserOut]:
    """Active users of the tenant, for the "Reviewing as" picker."""
    return [UserOut.model_validate(u) for u in svc.list_users(s, auth.tenant(s, tenant))]


@router.get("/clips", response_model=ClipPage)
def list_clips(
    s: SessionDep,
    tenant: str | None = None,
    project: str | None = None,
    status: Status | None = None,
    has_suggestion: bool | None = None,
    speaker_id: int | None = None,
    source_id: int | None = None,
    delivery: svc.DeliveryFilter | None = None,
    eligible: Annotated[bool | None, Query(description="only training-ready (true) or not (false)")] = None,
    text: Annotated[str | None, Query(max_length=200, description="words in the transcript")] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ClipPage:
    """Clips in project, recording and clip order: the review queue, or any slice of the library."""
    f = _filter(
        project,
        status,
        has_suggestion,
        speaker_id=speaker_id,
        source_id=source_id,
        eligible=eligible,
        delivery=delivery,
        text=text,
    )
    total, clips = svc.queue_page(s, auth.tenant(s, tenant), f, offset, limit)
    return ClipPage(total=total, items=[_summary(c) for c in clips])


def _detail(s: SessionDep, tenant: str | None, clip: Clip, f: svc.QueueFilter | None = None) -> ClipDetail:
    t = auth.tenant(s, tenant)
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
    clip = svc.get_clip(s, auth.tenant(s, tenant), clip_id)
    return _detail(s, tenant, clip, _filter(project, status, has_suggestion))


@router.get("/clips/{clip_id}/audio-link", response_model=ClipAudioLink)
def clip_audio_link(
    clip_id: int, s: SessionDep, response: Response, tenant: str | None = None
) -> ClipAudioLink:
    """Permanent HTTPS WAV URL; readability follows the existing object permissions."""
    clip = svc.get_clip(s, auth.tenant(s, tenant), clip_id)
    response.headers["Cache-Control"] = "no-store"
    if clip.wav_path and clip.wav_path.startswith("gs://"):
        bucket, _, object_name = clip.wav_path[5:].partition("/")
        return ClipAudioLink(url=f"https://storage.googleapis.com/{bucket}/{quote(object_name, safe='/')}")
    svc.audio_path(clip, "wav")
    return ClipAudioLink(url=f"/api/v1/clips/{clip_id}/audio?kind=wav")


@router.get("/clips/{clip_id}/audio", response_class=Response)
def clip_audio(
    clip_id: int, s: SessionDep, tenant: str | None = None, kind: Literal["wav", "archive"] = "wav"
) -> Response:
    """The clip's derived 24 kHz WAV or its archive FLAC (supports Range requests for seeking)."""
    clip = svc.get_clip(s, auth.tenant(s, tenant), clip_id)
    remote = svc.playback_url(clip, kind)
    if remote:
        return RedirectResponse(remote, status_code=307, headers={"Cache-Control": "no-store"})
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
    t = auth.tenant(s, tenant)
    clip = svc.get_clip(s, t, clip_id)
    user = auth.user(s, t, handle)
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


@router.put("/clips/{clip_id}/approve", response_model=ClipDetail)
def put_approve(
    clip_id: int, body: ApproveEdit, s: SessionDep, x_user: UserHandle = None, tenant: str | None = None
) -> ClipDetail:
    """Approve as heard: spans, verbatim text and languages, speaker, listening checks, split and the
    decision "approved", saved together as one revision."""

    def apply(c: Clip, u: User | None) -> Clip:
        svc.check_speaker(s, c, body.speaker_id)
        approval = rv.Approval(
            spans=[rv.Span(x.label, x.start_s, x.end_s, x.intensity, x.notes) for x in body.spans],
            verbatim=body.verbatim,
            languages=list(body.languages),
            speaker_id=body.speaker_id,
            split=body.split,
            quality=body.quality,
        )
        return rv.approve_as_heard(s, c, u, approval)

    return _edit(s, tenant, x_user, clip_id, body.revision, apply)


@router.put("/clips/{clip_id}/recording-rights", response_model=RightsResult)
def put_recording_rights(
    clip_id: int,
    body: RecordingRightsEdit,
    s: SessionDep,
    x_user: UserHandle = None,
    tenant: str | None = None,
) -> RightsResult:
    """Rights for the whole recording: applied to every clip cut from this clip's recording."""
    t = auth.tenant(s, tenant)
    clip = svc.get_clip(s, t, clip_id)
    user = auth.user(s, t, x_user)
    svc.require_writer(user)
    if body.revision != clip.revision:
        raise svc.StaleRevisionError(
            f"clip {clip.display_number} is at revision {clip.revision}, you edited revision {body.revision}"
        )
    expiry = body.expiry.isoformat() if body.expiry else None
    n = svc.set_recording_rights(
        s, t, clip, user, body.status, body.evidence_ref, body.permitted_scope, expiry
    )
    return RightsResult(clip=_detail(s, tenant, clip), clips_changed=n)
