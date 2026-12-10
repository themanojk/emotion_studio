"""Machine approval, for projects that chose it (Project.auto_approve): a built draft is approved
the way "Listen through" would approve it, but nobody listened. To stay honest every such
approval is made by the reviewer "auto", never by a person, and exports say so."""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db.models import ANNOTATOR, QUALITY_CHECKS, Clip, User
from .review import Approval, ReviewError, Span, approve_as_heard

logger = logging.getLogger(__name__)

AUTO_HANDLE = "auto"
LAUGH_LABELS = {"speaker_laughing_words", "standalone_laughter"}
AUTO_APPROVED_NOTE = (
    "\n\nThis project: the owner turned on automatic approval. Records whose review.reviewer is "
    '"{handle}" were approved by the machine without anyone listening: their delivery spans, '
    "verbatim text, speaker and listening checks are the machine's draft, not a person's review.\n"
)


def auto_reviewer(s: Session, tenant_id: int) -> User:
    """The tenant's machine reviewer, created on first use. Not a person and cannot log in."""
    u = s.scalar(select(User).where(User.tenant_id == tenant_id, User.handle == AUTO_HANDLE))
    if u is None:
        u = User(
            tenant_id=tenant_id,
            email="auto@machine.invalid",
            name="Automatic approval (nobody listened)",
            handle=AUTO_HANDLE,
            role=ANNOTATOR,
            is_active=False,
        )
        s.add(u)
        s.flush()
    return u


def guessed_spans(clip: Clip) -> list[Span]:
    """What the review screen pre-marks: one span per laughter suggestion ("speaker laughing words"
    when recognised words fall inside it, else "standalone laughter"), overlapping ones dropped;
    no suggestion means the whole clip as neutral."""
    spans: list[Span] = []
    for m in sorted(clip.machine_suggestions or [], key=lambda x: x["start_seconds"]):
        start = max(0.0, float(m["start_seconds"]))
        end = min(clip.duration_s, float(m["end_seconds"]))
        if end <= start or (spans and start < spans[-1].end_s):
            continue
        spoken = any(start < (w["start_seconds"] + w["end_seconds"]) / 2 < end for w in clip.words or [])
        spans.append(Span("speaker_laughing_words" if spoken else "standalone_laughter", start, end))
    return spans or [Span("neutral", 0.0, clip.duration_s)]


def auto_approve(s: Session, clip: Clip, robot: User) -> str | None:
    """Approve one untouched draft as the machine. Returns why it was left for a person, or None."""
    from ..db.ingest import untouched  # ingest -> package -> this module

    if not untouched(clip):
        return "a person already reviewed it"
    if not clip.speaker_id:
        return "no speaker was found"
    text = (clip.verbatim_text or clip.draft_text or "").strip()
    if not text:
        return "the transcript is empty"
    spans = guessed_spans(clip)
    expressive = any(sp.label in LAUGH_LABELS for sp in spans)
    quality = {
        k: True for k in QUALITY_CHECKS if k != "channel_mix_reviewed" and (k != "own_laugh" or expressive)
    }
    if clip.archive_channels and clip.archive_channels > 1:
        quality["channel_mix_reviewed"] = True
    try:
        approve_as_heard(
            s,
            clip,
            robot,
            Approval(
                spans=spans,
                verbatim=text,
                languages=[x for x in clip.language_verified or clip.language_requested if x in ("hi", "en")],
                speaker_id=clip.speaker_id,
                split="train" if clip.split == "unassigned" else clip.split,
                quality=quality,
            ),
            note="automatic approval: nobody listened",
        )
    except ReviewError as e:
        return str(e)
    return None


def auto_approve_clips(s: Session, clips: list[Clip], tenant_id: int) -> tuple[int, dict[str, int]]:
    """Approve every untouched draft among `clips`. Returns (approved, reasons the rest were left)."""
    robot = auto_reviewer(s, tenant_id)
    approved, left = 0, dict[str, int]()
    for c in clips:
        if c.review_status != "draft":
            continue
        why = auto_approve(s, c, robot)
        if why is None:
            approved += 1
        else:
            left[why] = left.get(why, 0) + 1
    logger.info(
        "Automatic approval: %d clips approved%s", approved, f"; left for a person: {left}" if left else ""
    )
    return approved, left
