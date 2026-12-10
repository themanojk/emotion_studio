"""Speakers: list them with their clip counts, name them, merge two ids of one voice."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Header

from ..db.repo import get_tenant
from ..services import clips as clip_svc
from ..services import speakers as svc
from .deps import SessionDep
from .schemas import MergeResult, SpeakerCreate, SpeakerMerge, SpeakerOut, SpeakerRename, SpeakerSummary

router = APIRouter(prefix="/api/v1", tags=["speakers"])
UserHandle = Annotated[str | None, Header(alias="X-User-Handle")]


def _summary(st: svc.SpeakerStats) -> SpeakerSummary:
    sp = st.speaker
    return SpeakerSummary(
        id=sp.id,
        key=sp.key,
        name=sp.name,
        clips=st.clips,
        confirmed=st.confirmed,
        approved=st.approved,
        eligible=st.eligible,
        laughing=st.laughing,
        seconds=st.seconds,
        recordings=st.recordings,
        sample_clip_id=st.sample_clip_id,
    )


@router.get("/speakers", response_model=list[SpeakerSummary])
def list_speakers(
    s: SessionDep, tenant: str | None = None, project: str | None = None
) -> list[SpeakerSummary]:
    """Every speaker (merged ones left out), most reviewed audio first."""
    return [_summary(st) for st in svc.list_speakers(s, get_tenant(s, tenant), project)]


@router.post("/speakers", response_model=SpeakerOut, status_code=201)
def create_speaker(
    body: SpeakerCreate,
    s: SessionDep,
    x_user: UserHandle = None,
    tenant: str | None = None,
    project: str | None = None,
) -> SpeakerOut:
    """Create a named speaker for selecting on future recordings."""
    t = get_tenant(s, tenant)
    speaker = svc.create(s, t, clip_svc.resolve_user(s, t, x_user), body.name, project)
    return SpeakerOut.model_validate(speaker)


@router.patch("/speakers/{speaker_id}", response_model=SpeakerOut)
def rename_speaker(
    speaker_id: int, body: SpeakerRename, s: SessionDep, x_user: UserHandle = None, tenant: str | None = None
) -> SpeakerOut:
    """Name a speaker (a blank name clears it)."""
    t = get_tenant(s, tenant)
    sp = svc.get_speaker(s, t, speaker_id)
    return SpeakerOut.model_validate(svc.rename(s, t, clip_svc.resolve_user(s, t, x_user), sp, body.name))


@router.post("/speakers/{speaker_id}/merge", response_model=MergeResult)
def merge_speaker(
    speaker_id: int, body: SpeakerMerge, s: SessionDep, x_user: UserHandle = None, tenant: str | None = None
) -> MergeResult:
    """This speaker is the same voice as `into_id`: its clips move there and it is retired."""
    t = get_tenant(s, tenant)
    sp, into = svc.get_speaker(s, t, speaker_id), svc.get_speaker(s, t, body.into_id)
    n = svc.merge(s, t, clip_svc.resolve_user(s, t, x_user), sp, into)
    return MergeResult(into=SpeakerOut.model_validate(into), clips_moved=n)
