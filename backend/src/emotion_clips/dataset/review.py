"""Review changes to a clip. Every change keeps the previous record in clip_revisions, bumps the
revision, and re-checks training eligibility. Only dataset/auto.py calls these for the machine,
and only in projects that turned automatic approval on, as the reviewer "auto"."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import pairwise
from typing import Any

from sqlalchemy.orm import Session, selectinload

from ..core.errors import UserError
from ..db.models import (
    DELIVERY_LABELS,
    INTENSITIES,
    QUALITY_CHECKS,
    REVIEW_STATUSES,
    SPLITS,
    Clip,
    ClipRevision,
    DeliverySpan,
    Source,
    Speaker,
    User,
)
from .contract import eligibility_problems
from .records import to_record


class ReviewError(UserError, ValueError):
    pass


@dataclass
class Span:
    label: str
    start_s: float
    end_s: float
    intensity: str | None = None
    notes: str | None = None


logger = logging.getLogger(__name__)


def _now() -> datetime:
    return datetime.now(UTC)


def problems(clip: Clip) -> list[str]:
    """Why this clip is not training-ready yet, under its project's rules."""
    return eligibility_problems(to_record(clip), clip.source.project.require_second_listener)


def recheck(clips: list[Clip]) -> int:
    """Recompute training_eligible after a project rule changed. Returns how many flipped."""
    flipped = 0
    for c in clips:
        ok = not problems(c)
        flipped += ok != c.training_eligible
        c.training_eligible = ok
    return flipped


def record_loads() -> tuple[Any, ...]:
    """Loader options for everything a clip's record reads: revising many clips in a batch
    (`revise(..., batch=True)`) loads them with these, so no clip costs a round trip of its own."""
    return (
        selectinload(Clip.spans).selectinload(DeliverySpan.reviewer),
        selectinload(Clip.source).selectinload(Source.project),
        selectinload(Clip.speaker),
        selectinload(Clip.reviewer),
        selectinload(Clip.second_reviewer),
        selectinload(Clip.speaker_reviewer),
    )


def revise(
    s: Session, clip: Clip, user: User | None, note: str, change: Callable[[], None], batch: bool = False
) -> Clip:
    """Snapshot the record, apply `change`, bump the revision and re-check eligibility.
    With `batch`, nothing is written yet (the caller flushes once for many clips): `change` must
    then set relationships as objects, since nothing is reloaded from the database."""
    s.add(
        ClipRevision(
            clip_id=clip.id,
            revision=clip.revision,
            record=to_record(clip),
            changed_by_id=user.id if user else None,
            note=note,
        )
    )
    change()
    clip.revision += 1
    logger.log(
        logging.DEBUG if batch else logging.INFO,
        "clip %s revision %d by %s: %s",
        clip.display_number,
        clip.revision,
        user.handle if user else "nobody",
        note,
    )
    if batch:
        clip.training_eligible = not problems(clip)
        return clip
    s.flush()
    s.refresh(clip)
    clip.training_eligible = not problems(clip)
    s.flush()
    return clip


def _checked(clip: Clip, spans: list[Span]) -> list[Span]:
    """Spans sorted by start; each inside the clip, with a known label, none overlapping."""
    ordered = sorted(spans, key=lambda x: x.start_s)
    for sp in ordered:
        if sp.label not in DELIVERY_LABELS:
            raise ReviewError(f"unknown label {sp.label!r}; use one of {', '.join(DELIVERY_LABELS)}")
        if sp.intensity is not None and sp.intensity not in INTENSITIES:
            raise ReviewError(f"intensity must be one of {', '.join(INTENSITIES)}")
        if not 0 <= sp.start_s < sp.end_s <= clip.duration_s + 1e-6:
            raise ReviewError(f"span {sp.start_s}-{sp.end_s}s is outside the clip (0-{clip.duration_s}s)")
    for a, b in pairwise(ordered):
        if b.start_s < a.end_s:
            raise ReviewError(f"spans overlap at {b.start_s}s")
    return ordered


def _replace_spans(clip: Clip, ordered: list[Span], user: User | None) -> None:
    clip.spans = [
        DeliverySpan(
            label=sp.label,
            start_s=round(sp.start_s, 3),
            end_s=round(sp.end_s, 3),
            intensity=sp.intensity,
            notes=sp.notes,
            reviewer=user,
            reviewed_at=_now(),
        )
        for sp in ordered
    ]


def set_spans(s: Session, clip: Clip, spans: list[Span], user: User | None) -> Clip:
    """Replace the reviewed delivery spans. Spans must lie inside the clip and must not overlap."""
    ordered = _checked(clip, spans)
    return revise(s, clip, user, "delivery spans", lambda: _replace_spans(clip, ordered, user))


@dataclass
class Approval:
    """Everything a listener confirms when they approve a clip as heard, in one step."""

    spans: list[Span]
    verbatim: str
    languages: list[str]
    speaker_id: int
    split: str
    quality: dict[str, bool]


def approve_as_heard(
    s: Session,
    clip: Clip,
    user: User | None,
    a: Approval,
    note: str = "review: approved as heard",
    batch: bool = False,
) -> Clip:
    """The first listener's whole review in one revision: the delivery spans, the verbatim text and
    languages, the speaker, the listening checks, the split, and the decision "approved".

    Every value comes from the request, i.e. from what the listener saw and accepted on screen; the
    caller is a person pressing "Approve as heard", or dataset/auto.py as the reviewer "auto"."""
    ordered = _checked(clip, a.spans)
    if not ordered:
        raise ReviewError("approve needs at least one reviewed delivery span")
    if not a.verbatim.strip():
        raise ReviewError("approve needs the verbatim text")
    if a.split not in SPLITS:
        raise ReviewError(f"split must be one of {', '.join(SPLITS)}")
    bad = set(a.quality) - set(QUALITY_CHECKS)
    if bad:
        raise ReviewError(f"unknown quality check(s): {', '.join(sorted(bad))}")
    failed = sorted(k for k, v in a.quality.items() if v is False)
    if failed:
        raise ReviewError(f"cannot approve with failed checks: {', '.join(failed)}; reject it instead")

    def change() -> None:
        _replace_spans(clip, ordered, user)
        clip.verbatim_text = a.verbatim.strip()
        clip.transcript_status = "corrected"
        clip.language_verified = list(a.languages)
        if clip.speaker_id != a.speaker_id:
            clip.speaker = s.get_one(Speaker, a.speaker_id)
        clip.speaker_status = "confirmed"
        clip.speaker_reviewer = user
        for k, v in a.quality.items():
            setattr(clip, k, v)
        clip.split = a.split
        clip.review_status = "approved"
        clip.rejection_reasons = []
        clip.reviewed_at = _now()
        clip.reviewer = user

    return revise(s, clip, user, note, change, batch)


def set_quality(s: Session, clip: Clip, user: User | None, **checks: bool | None) -> Clip:
    bad = set(checks) - set(QUALITY_CHECKS)
    if bad:
        raise ReviewError(f"unknown quality check(s): {', '.join(sorted(bad))}")

    def change() -> None:
        for k, v in checks.items():
            setattr(clip, k, v)

    return revise(s, clip, user, "quality checks", change)


def set_transcript(
    s: Session, clip: Clip, user: User | None, verbatim: str, languages: list[str] | None = None
) -> Clip:
    def change() -> None:
        clip.verbatim_text = verbatim.strip()
        clip.transcript_status = "corrected"
        if languages is not None:
            clip.language_verified = languages

    return revise(s, clip, user, "transcript", change)


def confirm_speaker(s: Session, clip: Clip, user: User | None, speaker_id: int) -> Clip:
    def change() -> None:
        clip.speaker_id = speaker_id
        clip.speaker_status = "confirmed"
        clip.speaker_reviewer_id = user.id if user else None

    return revise(s, clip, user, "speaker", change)


def set_review(
    s: Session,
    clip: Clip,
    user: User | None,
    status: str,
    reasons: list[str] | None = None,
    second: bool = False,
    split: str | None = None,
) -> Clip:
    """Record a review decision. `second=True` records the second listener."""
    if status not in REVIEW_STATUSES:
        raise ReviewError(f"status must be one of {', '.join(REVIEW_STATUSES)}")
    if split is not None and split not in SPLITS:
        raise ReviewError(f"split must be one of {', '.join(SPLITS)}")
    if status == "rejected" and not reasons:
        raise ReviewError("a rejection needs at least one reason")
    if second and user is not None and clip.reviewer_id == user.id:
        raise ReviewError("the second listener must be a different person from the first")

    def change() -> None:
        clip.review_status = status
        clip.rejection_reasons = list(reasons or [])
        clip.reviewed_at = _now()
        if second:
            clip.second_reviewer_id = user.id if user else None
        else:
            clip.reviewer_id = user.id if user else None
        if split is not None:
            clip.split = split

    return revise(s, clip, user, f"review: {status}", change)


def set_rights(
    s: Session,
    clip: Clip,
    user: User | None,
    status: str,
    evidence_ref: str | None = None,
    scope: str | None = None,
    expiry: str | None = None,
    batch: bool = False,
) -> Clip:
    def change() -> None:
        clip.rights_status = status
        clip.rights_evidence_ref, clip.rights_scope, clip.rights_expiry = evidence_ref, scope, expiry

    return revise(s, clip, user, "rights", change, batch)
