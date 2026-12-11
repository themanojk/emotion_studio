"""Routes for getting recordings in (upload) and datasets out (export, download)."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, File, Form, Header, Query, UploadFile
from fastapi.responses import FileResponse, RedirectResponse, Response

from ..core.media import console_url, signed_url
from ..dataset.auto import spot_check_tally
from ..dataset.package import Only
from ..db.models import Export
from ..services import audio_map as map_svc
from ..services import clips as clip_svc
from ..services import library as svc
from ..services import moments as moment_svc
from . import auth
from .deps import SessionDep
from .schemas import (
    AudioMap,
    ExportCreate,
    ExportOut,
    ExportsPage,
    ProjectSettings,
    ProjectSettingsEdit,
    ProjectSettingsResult,
    SourceOut,
    SourceRightsEdit,
    SourceRightsResult,
    SourceSpeakersEdit,
    UploadCheck,
    UploadCheckResult,
    UploadResult,
    YouTubeImport,
)

router = APIRouter(prefix="/api/v1")

UserHandle = Annotated[str | None, Header(alias="X-User-Handle")]


@router.post("/sources/check", response_model=UploadCheckResult, tags=["sources"])
def check_upload(body: UploadCheck, s: SessionDep, tenant: str | None = None) -> UploadCheckResult:
    """Is a file with these bytes already in the library? Asked before an upload, so a known
    recording is never sent again (the upload itself checks too)."""
    src = svc.find_upload(s, auth.tenant(s, tenant), body.sha256)
    return UploadCheckResult(source=SourceOut.model_validate(src) if src else None)


@router.post("/sources", response_model=UploadResult, status_code=201, tags=["sources"])
def upload_source(
    s: SessionDep,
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
    """Save a recording; scanning starts only through the explicit scan endpoint."""
    t = auth.tenant(s, tenant)
    user = auth.user(s, t, x_user)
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
    return UploadResult(source=SourceOut.model_validate(src), created=created, scan=None)


@router.post("/sources/youtube", response_model=UploadResult, status_code=201, tags=["sources"])
def import_youtube(
    body: YouTubeImport,
    s: SessionDep,
    x_user: UserHandle = None,
    tenant: str | None = None,
) -> UploadResult:
    """Import one authorized YouTube recording, reusing canonical IDs and exact decoded audio."""
    t = auth.tenant(s, tenant)
    user = auth.user(s, t, x_user)
    src, created = svc.import_youtube(s, t, user, body.url, body.permission, body.evidence_ref)
    return UploadResult(source=SourceOut.model_validate(src), created=created, scan=None)


@router.put("/sources/{source_id}/speakers", response_model=SourceOut, tags=["sources"])
def edit_source_speakers(
    source_id: int,
    body: SourceSpeakersEdit,
    s: SessionDep,
    x_user: UserHandle = None,
    tenant: str | None = None,
) -> SourceOut:
    """Add/remove participant tags without starting analysis or changing reviewed clips."""
    t = auth.tenant(s, tenant)
    source = svc.set_source_speakers(
        s, t, auth.user(s, t, x_user), source_id, body.speaker_ids, body.speaker_names
    )
    return SourceOut.model_validate(source)


@router.get("/sources/{source_id}/preview", response_class=Response, tags=["sources"])
def preview_source(source_id: int, s: SessionDep, tenant: str | None = None) -> Response:
    """Play the first 30 seconds without starting a scan."""
    value = svc.source_preview(s, auth.tenant(s, tenant), source_id)
    if value.startswith("gs://"):
        return RedirectResponse(signed_url(value), headers={"Cache-Control": "no-store"})
    return FileResponse(value, media_type="audio/wav")


@router.get("/sources/{source_id}/audio-map", response_model=AudioMap, tags=["sources"])
def source_audio_map(
    source_id: int,
    s: SessionDep,
    tenant: str | None = None,
    start_s: Annotated[float | None, Query(ge=0)] = None,
    end_s: Annotated[float | None, Query(gt=0)] = None,
    bins: Annotated[int, Query(ge=50, le=4000)] = 1500,
) -> AudioMap:
    """What is in an analysed recording, bin by bin: levels, voices, laughter, music, crowd."""
    return AudioMap.model_validate(
        map_svc.audio_map(s, auth.tenant(s, tenant), source_id, start_s, end_s, bins)
    )


@router.get("/sources/{source_id}/audio", response_class=Response, tags=["sources"])
def source_audio(source_id: int, s: SessionDep, tenant: str | None = None) -> Response:
    """The analysed recording as 16 kHz mono WAV, seekable (the audio map plays from it)."""
    src = moment_svc.get_source(s, auth.tenant(s, tenant), source_id)
    return FileResponse(map_svc.audio_path(src), media_type="audio/wav")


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
        gcs_folder=e.summary.get("gcs_folder"),
        gcs_zip=e.summary.get("gcs_uri"),
        console_url=console_url(str(e.summary.get("gcs_folder") or e.summary.get("gcs_uri")))
        if e.summary.get("gcs_folder") or e.summary.get("gcs_uri")
        else None,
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
    t = auth.tenant(s, tenant)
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
    t = auth.tenant(s, tenant)
    user = auth.user(s, t, x_user)
    return _export(svc.create_export(s, t, user, body.scope, only=Only(body.source_id, body.speaker_id)))


@router.post("/exports/{export_id}/bucket", response_model=ExportOut, tags=["exports"])
def publish_export(
    export_id: int, s: SessionDep, x_user: UserHandle = None, tenant: str | None = None
) -> ExportOut:
    """Put the package in the bucket unpacked (new exports are put there by themselves), and give
    its gs:// folder: the path to hand a training job."""
    t = auth.tenant(s, tenant)
    clip_svc.require_writer(auth.user(s, t, x_user))
    svc.publish_export_folder(s, t, export_id)
    exp = next(e for e in svc.list_exports(s, t) if e.id == export_id)
    return _export(exp)


@router.get("/exports/{export_id}/download", response_class=Response, tags=["exports"])
def download_export(export_id: int, s: SessionDep, tenant: str | None = None) -> Response:
    """The export as one ZIP."""
    t = auth.tenant(s, tenant)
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
    t = auth.tenant(s, tenant)
    src = moment_svc.get_source(s, t, source_id)
    user = auth.user(s, t, x_user)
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
    p = svc.project_settings(s, auth.tenant(s, tenant), project)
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
    t = auth.tenant(s, tenant)
    user = auth.user(s, t, x_user)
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
