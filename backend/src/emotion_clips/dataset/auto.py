"""Machine approval, for projects that chose it (Project.auto_approve): a built draft is approved
the way "Listen through" would approve it, but nobody listened. To stay honest every such
approval is made by the reviewer "auto", never by a person, and exports say so."""

from __future__ import annotations

import logging
import math
import random

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from ..db.models import ANNOTATOR, QUALITY_CHECKS, Clip, DeliverySpan, Source, User
from .review import Approval, ReviewError, Span, approve_as_heard

logger = logging.getLogger(__name__)

AUTO_HANDLE = "auto"
SPOT_CHECK_SHARE = 0.10  # of each batch the machine approves, a person listens to this share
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
    when recognised words fall inside it, else "standalone laughter"), "speaker smiling" for a
    smile suggestion, overlapping ones dropped; no suggestion means the whole clip as neutral."""
    spans: list[Span] = []
    for m in sorted(clip.machine_suggestions or [], key=lambda x: x["start_seconds"]):
        start = max(0.0, float(m["start_seconds"]))
        end = min(clip.duration_s, float(m["end_seconds"]))
        if end <= start or (spans and start < spans[-1].end_s):
            continue
        if m.get("label") == "smile_candidate":
            spans.append(Span("speaker_smiling", start, end))
            continue
        spoken = any(start < (w["start_seconds"] + w["end_seconds"]) / 2 < end for w in clip.words or [])
        spans.append(Span("speaker_laughing_words" if spoken else "standalone_laughter", start, end))
    return spans or [Span("neutral", 0.0, clip.duration_s)]


def auto_approve(s: Session, clip: Clip, robot: User, batch: bool = False) -> str | None:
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
            batch=batch,
        )
    except ReviewError as e:
        return str(e)
    return None


def pick_spot_checks(clips: list[Clip], share: float = SPOT_CHECK_SHARE) -> list[Clip]:
    """Mark a random tenth (at least one) of these machine-approved clips for a person to listen to.
    They stay approved; the spot-check queue shows them until a person approves or rejects them."""
    if not clips:
        return []
    picked = random.sample(clips, max(1, math.ceil(len(clips) * share)))
    for c in picked:
        c.spot_check = True
    s = Session.object_session(clips[0])
    if s is not None:
        s.flush()
    logger.info("Spot check: %d of %d machine-approved clips picked for a person", len(picked), len(clips))
    return picked


def spot_check_tally(s: Session, project_id: int) -> dict[str, int]:
    """Spot checks of a project: waiting for a person, confirmed by one, rejected by one."""
    from ..db.models import Source

    picked = s.scalars(
        select(Clip).join(Source).where(Source.project_id == project_id, Clip.is_current, Clip.spot_check)
    ).all()
    out = {"waiting": 0, "confirmed": 0, "rejected": 0}
    for c in picked:
        if c.review_status == "rejected":
            out["rejected"] += 1
        elif c.reviewer is not None and c.reviewer.handle == AUTO_HANDLE:
            out["waiting"] += 1
        else:
            out["confirmed"] += 1
    return out


def auto_approve_clips(s: Session, clips: list[Clip], tenant_id: int) -> tuple[int, dict[str, int]]:
    """Approve every untouched draft among `clips`. Returns (approved, reasons the rest were left)."""
    robot = auto_reviewer(s, tenant_id)
    done: list[Clip] = []
    left = dict[str, int]()
    # load what the records need for all the clips at once, then write them in one flush: one
    # clip at a time was ~7 round trips each (20 min for 1311 clips on a hosted database)
    drafts = [c.id for c in clips if c.review_status == "draft"]
    clips = (
        list(
            s.scalars(
                select(Clip)
                .where(Clip.id.in_(drafts))
                .options(
                    selectinload(Clip.spans).selectinload(DeliverySpan.reviewer),
                    selectinload(Clip.source).selectinload(Source.project),
                    selectinload(Clip.speaker),
                    selectinload(Clip.reviewer),
                    selectinload(Clip.second_reviewer),
                    selectinload(Clip.speaker_reviewer),
                )
                .order_by(Clip.id)
            )
        )
        if drafts
        else []
    )
    for c in clips:
        if c.review_status != "draft":
            continue
        why = auto_approve(s, c, robot, batch=True)
        if why is None:
            done.append(c)
        else:
            left[why] = left.get(why, 0) + 1
    s.flush()
    pick_spot_checks(done)
    approved = len(done)
    logger.info(
        "Automatic approval: %d clips approved%s", approved, f"; left for a person: {left}" if left else ""
    )
    return approved, left
