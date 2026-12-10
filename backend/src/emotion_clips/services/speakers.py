"""Speakers of a project: who they are (a name a person gives), how much reviewed audio each has,
and merging two ids the voice matcher split apart. A merge re-points every clip of the merged
speaker (one revision per clip), and later builds follow it."""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session, load_only, selectinload

from ..core.errors import UserError
from ..dataset import review as rv
from ..db.models import Clip, Project, Source, Speaker, Tenant, User
from ..db.repo import get_project, lock_project
from .clips import require_writer

NAME_MAX = 200

logger = logging.getLogger(__name__)


class SpeakerNotFoundError(LookupError):
    """No such speaker in this tenant."""


class SpeakerError(UserError):
    """A speaker change that does not make sense (merging into itself, a duplicate name, ...)."""


@dataclass
class SpeakerStats:
    speaker: Speaker
    clips: int = 0
    confirmed: int = 0
    approved: int = 0
    eligible: int = 0
    laughing: int = 0
    seconds: float = 0.0  # audio in approved clips
    recordings: list[str] = field(default_factory=list)
    sample_clip_id: int | None = None  # a clip to hear the voice in


def get_speaker(s: Session, tenant: Tenant, speaker_id: int) -> Speaker:
    sp = s.scalar(
        select(Speaker)
        .join(Project, Speaker.project_id == Project.id)
        .where(Speaker.id == speaker_id, Project.tenant_id == tenant.id)
    )
    if sp is None:
        raise SpeakerNotFoundError(f"speaker {speaker_id} not found")
    return sp


def list_speakers(s: Session, tenant: Tenant, project: str | None = None) -> list[SpeakerStats]:
    """Every speaker not merged away, most reviewed audio first, with what their clips amount to."""
    q = (
        select(Speaker)
        .join(Project, Speaker.project_id == Project.id)
        .where(Project.tenant_id == tenant.id, Speaker.merged_into_id.is_(None))
    )
    if project:
        q = q.where(Project.name == project)
    stats = {sp.id: SpeakerStats(sp) for sp in s.scalars(q)}
    clips = s.scalars(
        select(Clip)
        .where(Clip.speaker_id.in_(stats))
        .options(
            selectinload(Clip.spans),
            selectinload(Clip.source),
            # only what the totals need: whole clips are megabytes over a hosted database
            load_only(
                Clip.id,
                Clip.speaker_id,
                Clip.source_id,
                Clip.speaker_status,
                Clip.training_eligible,
                Clip.machine_suggestions,
                Clip.review_status,
                Clip.duration_s,
            ),
        )
        .join(Source, Clip.source_id == Source.id)
        .order_by(Source.seq, Clip.seq)
    ).all()
    recordings: dict[int, Counter[str]] = {i: Counter() for i in stats}
    best: dict[int, tuple[int, int]] = {}  # speaker -> (rank, clip id) of the sample clip
    for c in clips:
        st = stats[c.speaker_id]  # type: ignore[index]
        st.clips += 1
        st.confirmed += c.speaker_status == "confirmed"
        st.eligible += c.training_eligible
        st.laughing += any(sp.label != "neutral" for sp in c.spans) or bool(c.machine_suggestions)
        recordings[st.speaker.id][c.source.file_name] += 1
        if c.review_status == "approved":
            st.approved += 1
            st.seconds += c.duration_s or 0.0
        # the voice is best heard in an approved clip a person confirmed it in
        rank = (c.review_status == "approved") + (c.speaker_status == "confirmed")
        if c.review_status != "rejected" and rank > best.get(st.speaker.id, (-1, 0))[0]:
            best[st.speaker.id] = (rank, c.id)
    for i, st in stats.items():
        st.recordings = [name for name, _ in recordings[i].most_common()]
        st.sample_clip_id = best[i][1] if i in best else None
        st.seconds = round(st.seconds, 2)
    return sorted(stats.values(), key=lambda x: (-x.seconds, -x.clips, x.speaker.key))


def create(s: Session, tenant: Tenant, user: User | None, name: str, project: str | None = None) -> Speaker:
    """Create a named speaker before any recording or clips exist."""
    require_writer(user)
    name = name.strip()
    if not name or len(name) > NAME_MAX:
        raise SpeakerError(f"Enter a speaker name between 1 and {NAME_MAX} characters")
    proj = get_project(s, project or "default", tenant.slug)
    lock_project(s, proj.id)
    for existing in s.scalars(
        select(Speaker).where(Speaker.project_id == proj.id, Speaker.merged_into_id.is_(None))
    ):
        if existing.name and existing.name.casefold() == name.casefold():
            raise SpeakerError("A speaker with this name already exists in this project")
    speaker = Speaker(project_id=proj.id, key=f"speaker_{uuid4().hex}", name=name)
    s.add(speaker)
    s.flush()
    logger.info("speaker %s %r created by %s", speaker.key, name, user.handle if user else "nobody")
    return speaker


def rename(s: Session, tenant: Tenant, user: User | None, speaker: Speaker, name: str | None) -> Speaker:
    """Give a speaker a name (blank clears it). Names are unique within the project: two ids with
    the same name are one voice, so they should be merged instead."""
    require_writer(user)
    name = (name or "").strip() or None
    if name and len(name) > NAME_MAX:
        raise SpeakerError(f"a name can be at most {NAME_MAX} characters")
    if name:
        clash = s.scalar(
            select(Speaker)
            .where(
                Speaker.project_id == speaker.project_id,
                Speaker.id != speaker.id,
                Speaker.merged_into_id.is_(None),
            )
            .where(Speaker.name.ilike(name))
        )
        if clash is not None:
            raise SpeakerError(
                f"{clash.key} is already called {clash.name!r}; if it is the same voice, merge them"
            )
    old = speaker.name
    speaker.name = name
    s.flush()
    logger.info(
        "speaker %s renamed %r -> %r by %s", speaker.key, old, name, user.handle if user else "nobody"
    )
    return speaker


def _set_speaker(c: Clip, sp: Speaker) -> Callable[[], None]:
    def change() -> None:
        c.speaker = sp  # the object, not the id: a batch revision reloads nothing

    return change


def merge(s: Session, tenant: Tenant, user: User | None, speaker: Speaker, into: Speaker) -> int:
    """`speaker` is the same voice as `into`: move its clips over and retire it. Returns clips moved."""
    require_writer(user)
    if speaker.id == into.id:
        raise SpeakerError("a speaker cannot be merged into itself")
    if speaker.project_id != into.project_id:
        raise SpeakerError("speakers of different projects cannot be merged")
    if speaker.merged_into_id is not None or into.merged_into_id is not None:
        raise SpeakerError("one of these speakers was already merged into another")
    moved = 0
    # all the clips loaded at once and written in one flush: one at a time was ~7 round trips a
    # clip, over 15 minutes to merge a voice of 1134 clips on a hosted database
    clips = s.scalars(
        select(Clip).where(Clip.speaker_id == speaker.id).options(*rv.record_loads()).order_by(Clip.id)
    ).all()
    for c in clips:
        rv.revise(
            s, c, user, f"speaker {speaker.key} merged into {into.key}", _set_speaker(c, into), batch=True
        )
        moved += 1
    if speaker.name and not into.name:
        into.name, speaker.name = speaker.name, None
    speaker.merged_into_id = into.id
    s.flush()
    logger.info(
        "speaker %s (%s) merged into %s (%s) by %s: %d clips moved",
        speaker.key,
        speaker.name or into.name,
        into.key,
        into.name,
        user.handle if user else "nobody",
        moved,
    )
    return moved
