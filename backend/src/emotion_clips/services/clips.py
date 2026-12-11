"""Clip review use cases: who is acting, the review queue, one clip with its context, and
revision-checked edits. The API calls these; the review rules themselves live in dataset/review.py."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from sqlalchemy import Select, and_, func, or_, select
from sqlalchemy.orm import Session, defer, selectinload

from ..core.errors import UserError
from ..dataset import review as rv
from ..dataset.package import data_abs
from ..dataset.records import to_record
from ..dataset.review import ReviewError
from ..db.models import (
    ADMIN,
    ANNOTATOR,
    OWNER,
    QUALITY_CHECKS,
    Clip,
    ClipRevision,
    DeliverySpan,
    Project,
    Source,
    Speaker,
    Tenant,
    User,
)
from ..db.repo import acting_user

logger = logging.getLogger(__name__)
WRITE_ROLES = (OWNER, ADMIN, ANNOTATOR)


class ClipNotFoundError(LookupError):
    """No such clip in this tenant (clips of other tenants are reported the same way)."""


class ForbiddenError(UserError, PermissionError):
    """The acting user may not change data."""


class StaleRevisionError(UserError):
    """The clip changed since the client loaded it."""


# the queue's pseudo-statuses: clips that still need a (first) listener (undecided, or approved with
# only the decision saved), and approved clips with an
# expressive span that still need the second listener the contract asks for
TO_REVIEW = "to_review"
SECOND_LISTEN = "second_listen"
SPOT_CHECK = "spot_check"


DeliveryFilter = Literal[
    "neutral", "speaker_smiling", "speaker_laughing_words", "standalone_laughter", "expressive", "unlabeled"
]


@dataclass(frozen=True)
class QueueFilter:
    project: str | None = None
    status: str | None = None
    has_suggestion: bool | None = None
    speaker_id: int | None = None
    source_id: int | None = None
    eligible: bool | None = None
    delivery: DeliveryFilter | None = None
    text: str | None = None  # words in the reviewed or the machine transcript


def resolve_user(s: Session, tenant: Tenant, handle: str | None) -> User | None:
    """The user a request acts as: the active user with this handle, else the tenant's owner."""
    if not handle:
        return acting_user(s, tenant)
    u = s.scalar(select(User).where(User.tenant_id == tenant.id, User.handle == handle, User.is_active))
    if u is None:
        raise ForbiddenError(f"no active user '{handle}' in tenant '{tenant.slug}'")
    return u


def require_writer(user: User | None) -> User | None:
    """Viewers may look but not change anything. `None` (no users seeded) acts as the CLI does."""
    if user is not None and user.role not in WRITE_ROLES:
        raise ForbiddenError(f"'{user.handle}' has the {user.role} role and cannot change clips")
    return user


def list_users(s: Session, tenant: Tenant) -> list[User]:
    """Active users of the tenant, in the order they were created."""
    return list(s.scalars(select(User).where(User.tenant_id == tenant.id, User.is_active).order_by(User.id)))


def _queue_query(tenant: Tenant, f: QueueFilter) -> Select[Clip]:
    q = (
        select(Clip)
        .join(Source, Clip.source_id == Source.id)
        .join(Project, Source.project_id == Project.id)
        .where(Project.tenant_id == tenant.id)
        .order_by(Project.id, Source.seq, Clip.seq)
    )
    if f.project:
        q = q.where(Project.name == f.project)
    if f.speaker_id is not None:
        q = q.where(Clip.speaker_id == f.speaker_id)
    if f.source_id is not None:
        q = q.where(Clip.source_id == f.source_id)
    if f.eligible is not None:
        q = q.where(Clip.training_eligible.is_(f.eligible))
    if f.delivery is not None:
        spans = select(DeliverySpan.id).where(DeliverySpan.clip_id == Clip.id)
        if f.delivery == "unlabeled":
            q = q.where(~spans.exists())
        elif f.delivery == "expressive":
            q = q.where(spans.where(DeliverySpan.label != "neutral").exists())
        else:
            q = q.where(spans.where(DeliverySpan.label == f.delivery).exists())
    if f.text and f.text.strip():
        like = f"%{f.text.strip()}%"
        q = q.where(or_(Clip.verbatim_text.ilike(like), Clip.draft_text.ilike(like)))
    if f.status == TO_REVIEW:
        # undecided, or approved with the first listener's part unfinished (spans, text, speaker
        # or a listening check missing): both still need a listener
        any_span = select(DeliverySpan.id).where(DeliverySpan.clip_id == Clip.id)
        unfinished = and_(
            Clip.review_status == "approved",
            or_(
                ~any_span.exists(),
                Clip.speaker_status != "confirmed",
                Clip.verbatim_text.is_(None),
                # a listening check never answered (own_laugh is only asked of expressive clips)
                *(getattr(Clip, k).is_(None) for k in QUALITY_CHECKS if k != "own_laugh"),
            ),
        )
        q = q.where(or_(Clip.review_status.in_(("draft", "needs_correction")), unfinished))
    elif f.status == SECOND_LISTEN:
        # approved by one listener, with an expressive span, waiting for a different second listener
        expressive = select(DeliverySpan.id).where(
            DeliverySpan.clip_id == Clip.id, DeliverySpan.label != "neutral"
        )
        q = q.where(
            Clip.review_status == "approved",
            Clip.second_reviewer_id.is_(None),
            expressive.exists(),
            Project.require_second_listener.is_(True),
        )
    elif f.status == SPOT_CHECK:
        # approved by the machine and picked for a person; leaves once a person decides it
        robots = select(User.id).where(User.handle == "auto")
        q = q.where(Clip.spot_check.is_(True), Clip.review_status == "approved", Clip.reviewer_id.in_(robots))
    elif f.status:
        q = q.where(Clip.review_status == f.status)
    return q


LIST_DEFERRED = (Clip.words, Clip.metrics, Clip.transformations)


def queue_page(s: Session, tenant: Tenant, f: QueueFilter, offset: int, limit: int) -> tuple[int, list[Clip]]:
    """One page of the queue and the total: counted and sliced by the database, so a recording of
    a thousand clips doesn't cross the network whole for a page of fifty."""
    if f.has_suggestion is not None:  # filtered in Python (see queue)
        clips = queue(s, tenant, f)
        return len(clips), clips[offset : offset + limit]
    q = _queue_query(tenant, f)
    total = s.scalar(select(func.count()).select_from(q.with_only_columns(Clip.id).order_by(None).subquery()))
    return int(total or 0), queue(s, tenant, f, q.offset(offset).limit(limit))


def queue(s: Session, tenant: Tenant, f: QueueFilter, q: Select[Clip] | None = None) -> list[Clip]:
    """Every clip matching the filter, in review order (project, recording, clip number).
    The suggestion filter runs in Python: JSON array length differs between SQLite and Postgres."""
    clips = s.scalars(
        (_queue_query(tenant, f) if q is None else q).options(
            selectinload(Clip.spans),
            selectinload(Clip.source),
            selectinload(Clip.speaker),
            # the list shows none of these, and over a hosted database they are most of the bytes
            *(defer(col) for col in LIST_DEFERRED),
        )
    ).all()
    if f.has_suggestion is not None:
        clips = [c for c in clips if bool(c.machine_suggestions) == f.has_suggestion]
    return list(clips)


def get_clip(s: Session, tenant: Tenant, clip_id: int) -> Clip:
    """A clip of this tenant, or ClipNotFoundError."""
    c = s.scalar(
        select(Clip)
        .join(Source, Clip.source_id == Source.id)
        .join(Project, Source.project_id == Project.id)
        .where(Clip.id == clip_id, Project.tenant_id == tenant.id)
    )
    if c is None:
        raise ClipNotFoundError(f"clip {clip_id} not found")
    return c


def neighbours(s: Session, tenant: Tenant, clip: Clip, f: QueueFilter) -> tuple[int | None, int | None]:
    """Previous and next clip ids in the queue order, under the same filter."""
    rows = s.execute(_queue_query(tenant, f).with_only_columns(Clip.id, Clip.machine_suggestions)).all()
    if f.has_suggestion is not None:
        rows = [r for r in rows if bool(r.machine_suggestions) == f.has_suggestion]
    ids = [r.id for r in rows]
    if clip.id not in ids:
        return None, ids[0] if ids else None
    i = ids.index(clip.id)
    return (ids[i - 1] if i > 0 else None), (ids[i + 1] if i + 1 < len(ids) else None)


def detail(s: Session, tenant: Tenant, clip: Clip, f: QueueFilter) -> dict[str, Any]:
    """Everything the review page shows for one clip."""
    rec = to_record(clip)
    speakers = s.scalars(
        select(Speaker)
        .where(Speaker.project_id == clip.source.project_id, Speaker.merged_into_id.is_(None))
        .order_by(Speaker.key)
    ).all()
    revisions = s.scalars(
        select(ClipRevision).where(ClipRevision.clip_id == clip.id).order_by(ClipRevision.revision.desc())
    ).all()
    handles = {u.id: u.handle for u in list_users(s, tenant)}
    prev_id, next_id = neighbours(s, tenant, clip, f)
    return {
        "id": clip.id,
        "record": rec,
        "proposed_speaker": clip.speaker,
        "speakers": speakers,
        "eligibility_problems": rv.problems(clip),
        "revisions": [
            {
                "revision": r.revision,
                "note": r.note,
                "changed_by": handles.get(r.changed_by_id) if r.changed_by_id else None,
                "created_at": r.created_at,
            }
            for r in revisions
        ],
        "prev_id": prev_id,
        "next_id": next_id,
    }


def playback_url(clip: Clip, kind: str) -> str | None:
    """Sign only a tenant-checked clip's persisted private object reference."""
    from ..core.media import signed_url

    value = clip.wav_path if kind == "wav" else clip.archive_path
    return signed_url(value) if value and value.startswith("gs://") else None


def audio_path(clip: Clip, kind: str) -> Path:
    """The derived 24 kHz WAV or the archive FLAC of a clip, if the file is there."""
    rel = clip.wav_path if kind == "wav" else clip.archive_path
    if not rel:
        raise ClipNotFoundError(f"clip {clip.id} has no {kind} audio")
    p = data_abs(rel)
    if not p.is_file():
        raise ClipNotFoundError(f"audio file for clip {clip.id} is missing: {rel}")
    return p


def edit(
    s: Session,
    clip: Clip,
    user: User | None,
    revision: int,
    apply: Callable[[Clip, User | None], Clip],
) -> Clip:
    """Run one review change if the client saw the current revision."""
    require_writer(user)
    if revision != clip.revision:
        raise StaleRevisionError(
            f"clip {clip.display_number} is at revision {clip.revision}, you edited revision {revision}"
        )
    out = apply(clip, user)
    logger.info(
        "Clip %s revised to %d by %s", clip.display_number, out.revision, user.handle if user else "-"
    )
    return out


def set_recording_rights(
    s: Session,
    tenant: Tenant,
    clip: Clip,
    user: User | None,
    status: str,
    evidence_ref: str | None,
    scope: str | None,
    expiry: str | None,
) -> int:
    """Rights belong to the recording: apply them to every clip cut from this clip's recording
    (each clip gets its own revision). Clips that already carry exactly these rights are left
    alone. Returns how many clips changed."""
    require_writer(user)
    return apply_source_rights(s, tenant, clip.source, user, status, evidence_ref, scope, expiry)


def apply_source_rights(
    s: Session,
    tenant: Tenant,
    source: Source,
    user: User | None,
    status: str,
    evidence_ref: str | None,
    scope: str | None,
    expiry: str | None,
) -> int:
    """Record the rights decision on the recording and copy it to each of its clips (a revision
    per changed clip). Clips built later take it from the recording. Returns clips changed."""
    require_writer(user)
    if status not in ("pending", "approved", "rejected"):
        raise ReviewError("rights status must be pending, approved or rejected")
    source.rights_status, source.rights_evidence_ref = status, evidence_ref
    source.rights_scope, source.rights_expiry = scope, expiry
    source.rights_set_by_id = user.id if user else None
    source.rights_set_at = datetime.now(UTC)
    # loaded at once and written in one flush (see review.record_loads): a recording split into
    # a thousand clips would otherwise take minutes of round trips
    siblings = s.scalars(
        _queue_query(tenant, QueueFilter()).where(Clip.source_id == source.id).options(*rv.record_loads())
    ).all()
    changed = 0
    for c in siblings:
        same = (c.rights_status, c.rights_evidence_ref, c.rights_scope, c.rights_expiry) == (
            status,
            evidence_ref,
            scope,
            expiry,
        )
        if not same:
            rv.set_rights(s, c, user, status, evidence_ref, scope, expiry, batch=True)
            changed += 1
    s.flush()
    logger.info(
        "Rights %s set on %d clip(s) of %s by %s",
        status,
        changed,
        source.file_name,
        user.handle if user else "-",
    )
    return changed


def check_speaker(s: Session, clip: Clip, speaker_id: int) -> None:
    """A clip can only be assigned a speaker of its own project."""
    sp = s.get(Speaker, speaker_id)
    if sp is None or sp.project_id != clip.source.project_id:
        raise ReviewError(f"speaker {speaker_id} is not a speaker of this project")
