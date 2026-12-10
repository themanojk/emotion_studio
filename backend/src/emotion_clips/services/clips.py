"""Clip review use cases: who is acting, the review queue, one clip with its context, and
revision-checked edits. The API calls these; the review rules themselves live in dataset/review.py."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import Select, select
from sqlalchemy.orm import Session, selectinload

from ..core.errors import UserError
from ..dataset.contract import eligibility_problems
from ..dataset.package import data_abs
from ..dataset.records import to_record
from ..dataset.review import ReviewError
from ..db.models import (
    ADMIN,
    ANNOTATOR,
    OWNER,
    Clip,
    ClipRevision,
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


# the queue's pseudo-status for clips that still need a listener
TO_REVIEW = "to_review"


@dataclass(frozen=True)
class QueueFilter:
    project: str | None = None
    status: str | None = None
    has_suggestion: bool | None = None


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
    if f.status == TO_REVIEW:
        q = q.where(Clip.review_status.in_(("draft", "needs_correction")))
    elif f.status:
        q = q.where(Clip.review_status == f.status)
    return q


def queue(s: Session, tenant: Tenant, f: QueueFilter) -> list[Clip]:
    """Every clip matching the filter, in review order (project, recording, clip number).
    The suggestion filter runs in Python: JSON array length differs between SQLite and Postgres."""
    clips = s.scalars(
        _queue_query(tenant, f).options(
            selectinload(Clip.spans), selectinload(Clip.source), selectinload(Clip.speaker)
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
    ids = [c.id for c in queue(s, tenant, f)]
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
        "eligibility_problems": eligibility_problems(rec),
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


def check_speaker(s: Session, clip: Clip, speaker_id: int) -> None:
    """A clip can only be assigned a speaker of its own project."""
    sp = s.get(Speaker, speaker_id)
    if sp is None or sp.project_id != clip.source.project_id:
        raise ReviewError(f"speaker {speaker_id} is not a speaker of this project")
