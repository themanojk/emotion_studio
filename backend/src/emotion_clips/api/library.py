"""Routes for getting recordings in (upload) and datasets out (export, download)."""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, File, Form, Header, UploadFile
from fastapi.responses import FileResponse, RedirectResponse, Response

from ..dataset.auto import spot_check_tally
from ..dataset.package import Only
from ..db.models import Export
from ..db.repo import get_tenant
from ..services import clips as clip_svc
from ..services import library as svc
from ..services import moments as moment_svc
from .deps import SessionDep
from .moments import EnqueueDep, run_out
from .schemas import (
    ExportCreate,
    ExportOut,
    ExportsPage,
    ProjectSettings,
    ProjectSettingsEdit,
    ProjectSettingsResult,
    SourceOut,
    SourceRightsEdit,
    SourceRightsResult,
    UploadResult,
    YouTubeImport,
)

router = APIRouter(prefix="/api/v1")

UserHandle = Annotated[str | None, Header(alias="X-User-Handle")]


@router.post("/sources", response_model=UploadResult, status_code=201, tags=["sources"])
def upload_source(
    s: SessionDep,
    enqueue: EnqueueDep,
    file: Annotated[UploadFile, File(description="a recording: wav, mp3, m4a, flac, ...")],
    permission: Annotated[
        bool, Form(description="the uploader confirms the recording may be used for TTS training")
    ] = False,
    evidence_ref: Annotated[str | None, Form(description="permission record reference")] = None,
    youtube_video_id: Annotated[
        str | None, Form(max_length=2048, description="original YouTube video ID or URL")
    ] = None,
    speaker_ids: Annotated[list[int] | None, Form(description="existing speakers in this project")] = None,
    speaker_names: Annotated[list[str] | None, Form(description="new participant names")] = None,
    x_user: UserHandle = None,
    tenant: str | None = None,
) -> UploadResult:
    """Add a recording to the library and queue its scan for laughter."""
    t = get_tenant(s, tenant)
    user = clip_svc.resolve_user(s, t, x_user)
    src, created = svc.save_upload(
        s,
        t,
        user,
        file.filename or "recording",
        file.file,
        None,
        permission,
        evidence_ref,
        youtube_video_id,
        speaker_ids,
        speaker_names,
    )
    scan = None
    if created:  # the same audio again keeps its moments and answers; scan it from its page
        # a scan that can't be queued (no Redis) shows as failed on the recording's page, with
        # what to start; the upload itself still counts
        with contextlib.suppress(moment_svc.QueueUnavailableError):
            scan = moment_svc.start_scan(s, t, src.id, user, enqueue)
    return UploadResult(
        source=SourceOut.model_validate(src), created=created, scan=run_out(scan) if scan else None
    )


@router.post("/sources/youtube", response_model=UploadResult, status_code=201, tags=["sources"])
def import_youtube(
    body: YouTubeImport,
    s: SessionDep,
    enqueue: EnqueueDep,
    x_user: UserHandle = None,
    tenant: str | None = None,
) -> UploadResult:
    """Import one authorized YouTube recording, reusing canonical IDs and exact decoded audio."""
    t = get_tenant(s, tenant)
    user = clip_svc.resolve_user(s, t, x_user)
    src, created = svc.import_youtube(s, t, user, body.url, body.permission, body.evidence_ref)
    scan = None
    if created:
        with contextlib.suppress(moment_svc.QueueUnavailableError):
            scan = moment_svc.start_scan(s, t, src.id, user, enqueue)
    return UploadResult(
        source=SourceOut.model_validate(src), created=created, scan=run_out(scan) if scan else None
    )


def _export(e: Export) -> ExportOut:
    return ExportOut(
        id=e.id,
        name=Path(e.path).name,
        created_at=e.created_at,
        scope=str(e.summary.get("scope", "all")),
        clip_count=e.clip_count,
        minutes=e.minutes,
        schema_version=e.schema_version,
        source_id=e.summary.get("source_id"),
        speaker_id=e.summary.get("speaker_id"),
    )


@router.get("/exports", response_model=ExportsPage, tags=["exports"])
def list_exports(
    s: SessionDep,
    tenant: str | None = None,
    source_id: int | None = None,
    speaker_id: int | None = None,
) -> ExportsPage:
    """Exports so far, newest first, and how many clips each scope would hold now (of one
    recording and/or speaker when given)."""
    t = get_tenant(s, tenant)
    return ExportsPage(
        exports=[_export(e) for e in svc.list_exports(s, t)],
        counts=svc.scope_counts(s, t, only=Only(source_id, speaker_id)),
        blocking=svc.blocking(s, t),
    )


@router.post("/exports", response_model=ExportOut, status_code=201, tags=["exports"])
def create_export(
    body: ExportCreate, s: SessionDep, x_user: UserHandle = None, tenant: str | None = None
) -> ExportOut:
    """Write a dataset package (manifest.jsonl, annotations, audio, contract, index.html) and its ZIP."""
    t = get_tenant(s, tenant)
    user = clip_svc.resolve_user(s, t, x_user)
    return _export(svc.create_export(s, t, user, body.scope, only=Only(body.source_id, body.speaker_id)))


@router.get("/exports/{export_id}/download", response_class=Response, tags=["exports"])
def download_export(export_id: int, s: SessionDep, tenant: str | None = None) -> Response:
    """The export as one ZIP."""
    t = get_tenant(s, tenant)
    remote = svc.export_playback(s, t, export_id)
    if remote:
        return RedirectResponse(remote, headers={"Cache-Control": "no-store"})
    z = svc.zip_path(s, t, export_id)
    return FileResponse(z, media_type="application/zip", filename=z.name)


@router.put("/sources/{source_id}/rights", response_model=SourceRightsResult, tags=["sources"])
def set_source_rights(
    source_id: int,
    body: SourceRightsEdit,
    s: SessionDep,
    x_user: UserHandle = None,
    tenant: str | None = None,
) -> SourceRightsResult:
    """Permission to use a recording: saved on the recording and copied to all its clips."""
    t = get_tenant(s, tenant)
    src = moment_svc.get_source(s, t, source_id)
    user = clip_svc.resolve_user(s, t, x_user)
    expiry = body.expiry.isoformat() if body.expiry else None
    n = clip_svc.apply_source_rights(
        s, t, src, user, body.status, body.evidence_ref, body.permitted_scope, expiry
    )
    return SourceRightsResult(source=SourceOut.model_validate(src), clips_changed=n)


@router.get("/project-settings", response_model=ProjectSettings, tags=["projects"])
def get_project_settings(
    s: SessionDep, tenant: str | None = None, project: str | None = None
) -> ProjectSettings:
    """The project's review rules."""
    p = svc.project_settings(s, get_tenant(s, tenant), project)
    return ProjectSettings(
        project=p.name,
        require_second_listener=p.require_second_listener,
        auto_approve=p.auto_approve,
        spot_checks=spot_check_tally(s, p.id),
    )


@router.put("/project-settings", response_model=ProjectSettingsResult, tags=["projects"])
def set_project_settings(
    body: ProjectSettingsEdit,
    s: SessionDep,
    x_user: UserHandle = None,
    tenant: str | None = None,
    project: str | None = None,
) -> ProjectSettingsResult:
    """Change the project's review rules (owner or admin); every clip's readiness is rechecked.
    Turning automatic approval on also approves the drafts already waiting."""
    t = get_tenant(s, tenant)
    user = clip_svc.resolve_user(s, t, x_user)
    p = svc.project_settings(s, t, project)
    n, approved, left = 0, 0, dict[str, int]()
    if body.require_second_listener is not None:
        p, n = svc.set_second_listener(s, t, user, body.require_second_listener, project)
    if body.auto_approve is not None:
        p, approved, left = svc.set_auto_approve(s, t, user, body.auto_approve, project)
    return ProjectSettingsResult(
        project=p.name,
        require_second_listener=p.require_second_listener,
        auto_approve=p.auto_approve,
        spot_checks=spot_check_tally(s, p.id),
        clips_changed=n,
        clips_approved=approved,
        clips_left=left,
    )
