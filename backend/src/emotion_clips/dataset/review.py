"""Review changes to a clip. Every change keeps the previous record in clip_revisions, bumps the
revision, and re-checks training eligibility; nothing here is called by machine steps."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import pairwise

from sqlalchemy.orm import Session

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


def _now() -> datetime:
    return datetime.now(UTC)


def revise(s: Session, clip: Clip, user: User | None, note: str, change: Callable[[], None]) -> Clip:
    """Snapshot the record, apply `change`, bump the revision and re-check eligibility."""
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
    s.flush()
    s.refresh(clip)
    clip.training_eligible = not eligibility_problems(to_record(clip))
    s.flush()
    return clip


def set_spans(s: Session, clip: Clip, spans: list[Span], user: User | None) -> Clip:
    """Replace the reviewed delivery spans. Spans must lie inside the clip and must not overlap."""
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

    def change() -> None:
        clip.spans = [
            DeliverySpan(
                label=sp.label,
                start_s=round(sp.start_s, 3),
                end_s=round(sp.end_s, 3),
                intensity=sp.intensity,
                notes=sp.notes,
                reviewer_id=user.id if user else None,
                reviewed_at=_now(),
            )
            for sp in ordered
        ]

    return revise(s, clip, user, "delivery spans", change)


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
) -> Clip:
    def change() -> None:
        clip.rights_status = status
        clip.rights_evidence_ref, clip.rights_scope, clip.rights_expiry = evidence_ref, scope, expiry

    return revise(s, clip, user, "rights", change)
