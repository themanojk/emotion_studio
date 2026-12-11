"""Recordings in and datasets out: uploads into data/sources/, and dataset packages (the
reference-package format) into data/exports/, listed and downloadable from the app."""

from __future__ import annotations

import hashlib
import logging
import re
import shutil
import time
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import BinaryIO
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from ..core.errors import UserError
from ..core.media import local_media, store_file
from ..core.settings import get_settings
from ..dataset.package import SCOPES, Only, count_project_clips, export_package, project_clips
from ..db.models import Clip, Export, Project, Source, SourceVideo, Speaker, Tenant, User
from ..db.repo import add_source, file_sha256, get_project, lock_key, lock_project
from ..pipeline.audio import AUDIO_EXTS
from ..pipeline.identity import NORMALIZATION, download_youtube, normalized_sha256, snippet_bytes, youtube_id
from .clips import ClipNotFoundError, ForbiddenError, apply_source_rights, require_writer

logger = logging.getLogger(__name__)

SAFE = re.compile(r"[^A-Za-z0-9._ -]+")


class UploadError(UserError):
    pass


class DuplicateUploadError(UserError):
    """The project already contains this video or exact recording."""


def _upload_speaker(
    s: Session, proj: Project, speaker_id: int | None, speaker_name: str | None
) -> Speaker | None:
    name = (speaker_name or "").strip()
    if speaker_id is not None and name:
        raise UploadError("Choose an existing speaker or enter a new name, not both")
    if speaker_id is not None:
        speaker = s.scalar(select(Speaker).where(Speaker.id == speaker_id, Speaker.project_id == proj.id))
        if speaker is None or speaker.merged_into_id is not None:
            raise UploadError("Choose an active speaker from this project")
        return speaker
    if not name:
        return None
    if len(name) > 200:
        raise UploadError("Speaker name must be at most 200 characters")
    for speaker in s.scalars(
        select(Speaker).where(Speaker.project_id == proj.id, Speaker.merged_into_id.is_(None))
    ):
        if speaker.name and speaker.name.casefold() == name.casefold():
            return speaker
    speaker = Speaker(project_id=proj.id, key=f"upload_{uuid4().hex}", name=name)
    s.add(speaker)
    s.flush()
    return speaker


def _video_source(s: Session, proj: Project, video_id: str) -> Source | None:
    origin = s.scalar(
        select(SourceVideo).where(SourceVideo.project_id == proj.id, SourceVideo.video_id == video_id)
    )
    if origin:
        return s.get_one(Source, origin.source_id)
    return s.scalar(select(Source).where(Source.project_id == proj.id, Source.youtube_video_id == video_id))


def _safe_name(name: str) -> str:
    base = SAFE.sub("_", Path(name).name).strip(" .") or "recording"
    return base[:200]


def save_upload(
    s: Session,
    tenant: Tenant,
    user: User | None,
    file_name: str,
    stream: BinaryIO,
    project: str | None = None,
    permission: bool = False,
    evidence_ref: str | None = None,
    youtube_video_id: str | None = None,
    speaker_ids: list[int] | None = None,
    speaker_names: list[str] | None = None,
) -> tuple[Source, bool]:
    """Ingest authorized audio with optional video identity and a speaker declarations."""
    require_writer(user)
    name = _safe_name(file_name)
    if Path(name).suffix.lower() not in AUDIO_EXTS:
        raise UploadError(f"{name}: not an audio file ({', '.join(sorted(AUDIO_EXTS))})")
    if not permission:
        raise UploadError("Confirm permission to ingest this recording for TTS training")
    video_id = youtube_id(youtube_video_id) if youtube_video_id else None
    if video_id and not (evidence_ref or "").strip():
        raise UploadError("YouTube audio requires an authorization evidence reference")
    proj = get_project(s, project or "default", tenant.slug)
    if video_id and (existing := _video_source(s, proj, video_id)):
        raise DuplicateUploadError(f"This YouTube video has already been uploaded (recording #{existing.id})")
    folder = get_settings().data / "sources"
    folder.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=folder) as temporary:
        # the bytes are hashed as they arrive, and nothing is locked meanwhile: a long upload
        # holds up nobody, and an exact copy of a known recording is refused before any decoding
        tmp = Path(temporary) / name
        size, digest = 0, hashlib.sha256()
        with tmp.open("wb") as out:
            while chunk := stream.read(1 << 20):
                size += len(chunk)
                if size > get_settings().upload_max_bytes:
                    raise UploadError("Recording exceeds the configured upload size limit")
                digest.update(chunk)
                out.write(chunk)
        if not size:
            raise UploadError(f"{name} is empty")
        lock_project(s, proj.id)
        if video_id and (existing := _video_source(s, proj, video_id)):
            raise DuplicateUploadError(
                f"This YouTube video has already been uploaded (recording #{existing.id})"
            )
        if known := find_upload(s, tenant, digest.hexdigest(), project):
            raise DuplicateUploadError(f"This audio has already been uploaded (recording #{known.id})")
        declared = [_upload_speaker(s, proj, speaker_id, None) for speaker_id in (speaker_ids or [])]
        declared += [_upload_speaker(s, proj, None, name) for name in (speaker_names or [])]
        speakers = list({speaker.id: speaker for speaker in declared if speaker is not None}.values())
        src, created = _register_media(
            s,
            tenant,
            user,
            proj,
            tmp,
            name,
            evidence_ref,
            video_id,
            reject_duplicates=True,
            byte_sha256=digest.hexdigest(),
        )
        if speakers:
            src.upload_speakers = speakers
            src.num_speakers = len(speakers)
            s.flush()
        logger.info(
            "upload %s (%.1f MB) by %s: %s as recording #%s",
            name,
            size / 1e6,
            user.handle if user else "nobody",
            "added" if created else "already in the library",
            src.seq,
        )
        return src, created


def find_upload(s: Session, tenant: Tenant, sha256: str, project: str | None = None) -> Source | None:
    """The recording with exactly these bytes, if the project has it: lets the app say "already
    uploaded" before sending a large file at all."""
    proj = get_project(s, project or "default", tenant.slug)
    return s.scalar(select(Source).where(Source.project_id == proj.id, Source.sha256 == sha256.lower()))


def _register_media(
    s: Session,
    tenant: Tenant,
    user: User | None,
    proj: Project,
    path: Path,
    name: str,
    evidence_ref: str | None,
    video_id: str | None = None,
    reject_duplicates: bool = False,
    byte_sha256: str | None = None,
) -> tuple[Source, bool]:
    """`byte_sha256`: the file's hash, when the caller already has it. The file may then be moved
    into the cache (it is the caller's temporary copy), not copied."""
    digest = normalized_sha256(path)
    src = s.scalar(select(Source).where(Source.project_id == proj.id, Source.normalized_sha256 == digest))
    if src is not None and reject_duplicates:
        raise DuplicateUploadError(f"This audio has already been uploaded (recording #{src.id})")
    created = False
    if src is None:
        # A full byte hash in the local cache name prevents same-name concurrent uploads clobbering audio.
        dest = get_settings().data / "sources" / f"{byte_sha256 or file_sha256(path)}{path.suffix.lower()}"
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.exists() and byte_sha256:
            path.replace(dest)  # same folder, same disk: a rename, not another 4 GB written
        elif not dest.exists():
            from tempfile import NamedTemporaryFile

            with NamedTemporaryFile(dir=dest.parent, delete=False) as cached:
                staging = Path(cached.name)
            try:
                shutil.copyfile(path, staging)
                staging.replace(dest)
            finally:
                staging.unlink(missing_ok=True)
        src, created = add_source(s, dest, proj.name, tenant=tenant.slug)
        if not created and reject_duplicates:
            raise DuplicateUploadError(f"This audio has already been uploaded (recording #{src.id})")
        src.normalized_sha256, src.normalization_profile = digest, NORMALIZATION
        if created:
            src.file_name = name
            src.youtube_video_id = video_id
            src.licence_note = "authorized YouTube recording" if video_id else "authorized recording"
        src.path = store_file(dest, f"tenants/{tenant.id}/projects/{proj.id}/raw", original_name=name)
    if created:
        apply_source_rights(s, tenant, src, user, "approved", evidence_ref or None, None, None)
    # A duplicate must never silently overwrite a person's rejection or previously recorded rights.
    if video_id:
        if src.youtube_video_id is None:
            src.youtube_video_id = video_id
        s.add(
            SourceVideo(
                project_id=proj.id,
                source_id=src.id,
                video_id=video_id,
                evidence_ref=evidence_ref or "",
                authorized_by_id=user.id if user else None,
            )
        )
    s.flush()
    return src, created


def import_youtube(
    s: Session,
    tenant: Tenant,
    user: User | None,
    url: str,
    permission: bool,
    evidence_ref: str,
    project: str | None = None,
) -> tuple[Source, bool]:
    """Authorize, claim video identity before download, then reuse exact audio and provenance."""
    require_writer(user)
    if not permission or not evidence_ref.strip():
        raise UploadError("YouTube ingestion requires permission and an authorization evidence reference")
    video_id = youtube_id(url)
    proj = get_project(s, project or "default", tenant.slug)
    # Claim this video only (not the project) through the download: a second request for the same
    # video waits and then reuses it, while uploads, builds and reviews carry on meanwhile. A
    # crashed request rolls its claim back.
    lock_key(s, f"youtube:{proj.id}:{video_id}", proj.id)
    existing = _video_source(s, proj, video_id)
    if existing:
        return existing, False
    folder = get_settings().data / "sources"
    folder.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=folder) as temporary:
        t0 = time.perf_counter()
        path = download_youtube(video_id, Path(temporary))
        logger.info("youtube %s downloaded in %.0f s", video_id, time.perf_counter() - t0)
        lock_project(s, proj.id)  # only now, for the short registration
        return _register_media(
            s,
            tenant,
            user,
            proj,
            path,
            f"{video_id}{path.suffix}",
            evidence_ref.strip(),
            video_id,
        )


def set_source_speakers(
    s: Session,
    tenant: Tenant,
    user: User | None,
    source_id: int,
    speaker_ids: list[int],
    speaker_names: list[str],
) -> Source:
    """Edit recording participants without overwriting speaker decisions on existing clips."""
    from .moments import get_source

    require_writer(user)
    source = get_source(s, tenant, source_id)
    lock_project(s, source.project_id)
    declared = [_upload_speaker(s, source.project, speaker_id, None) for speaker_id in speaker_ids]
    declared += [_upload_speaker(s, source.project, None, name) for name in speaker_names]
    source.upload_speakers = list(
        {speaker.id: speaker for speaker in declared if speaker is not None}.values()
    )
    source.num_speakers = len(source.upload_speakers) or None
    s.flush()
    logger.info(
        "recording #%s speakers set to %s by %s",
        source.seq,
        [sp.name or sp.key for sp in source.upload_speakers],
        user.handle if user else "nobody",
    )
    return source


def source_preview(s: Session, tenant: Tenant, source_id: int) -> str:
    """Cache a short playback preview without launching detection or changing review state."""
    from .moments import get_source

    source = get_source(s, tenant, source_id)
    if not source.path:
        raise ClipNotFoundError("Recording audio is unavailable")
    folder = get_settings().data / "source-previews"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{source.id}-{source.sha256}-30.wav"
    if not path.exists():
        audio = snippet_bytes(local_media(source.path), 0, 30)
        from tempfile import NamedTemporaryFile

        with NamedTemporaryFile(dir=folder, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(audio)
        try:
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
    return store_file(path, f"tenants/{tenant.id}/projects/{source.project_id}/previews")


def scope_counts(
    s: Session, tenant: Tenant, project: str | None = None, only: Only | None = None
) -> dict[str, int]:
    """How many clips each export scope would hold (of one recording / speaker if `only`)."""
    proj = get_project(s, project or "default", tenant.slug)
    return {scope: count_project_clips(s, proj, scope, only) for scope in SCOPES}


def blocking(s: Session, tenant: Tenant, project: str | None = None) -> dict[str, int]:
    """Why approved clips are not training-ready yet: {open gate: how many clips it holds back}."""
    from collections import Counter

    from ..dataset.review import problems

    proj = get_project(s, project or "default", tenant.slug)
    held = Counter[str]()
    held_back = s.scalars(
        select(Clip)
        .join(Source)
        .where(
            Source.project_id == proj.id,
            Clip.is_current,
            Clip.review_status == "approved",
            Clip.training_eligible.is_(False),
        )
        .options(selectinload(Clip.spans), selectinload(Clip.source))
    )
    for c in held_back:
        held.update(problems(c))
    return dict(held.most_common())


def list_exports(s: Session, tenant: Tenant) -> list[Export]:
    """The tenant's exports, newest first."""
    return list(
        s.scalars(
            select(Export)
            .join(Project, Export.project_id == Project.id)
            .where(Project.tenant_id == tenant.id)
            .order_by(Export.id.desc())
        )
    )


def _only_label(s: Session, proj: Project, only: Only | None) -> tuple[str, str]:
    """(folder name part, words) for the part of the project being exported; checks it exists."""
    parts, words = [], []
    if only and only.source_id is not None:
        src = s.get(Source, only.source_id)
        if src is None or src.project_id != proj.id:
            raise ClipNotFoundError(f"recording {only.source_id} not found")
        parts.append(f"rec{src.seq}")
        words.append(f"recording {src.file_name}")
    if only and only.speaker_id is not None:
        spk = s.get(Speaker, only.speaker_id)
        if spk is None or spk.project_id != proj.id:
            raise ClipNotFoundError(f"speaker {only.speaker_id} not found")
        parts.append(f"spk{spk.id}")
        words.append(f"speaker {spk.name or spk.key}")
    return "".join(f"-{p}" for p in parts), " and ".join(words)


def create_export(
    s: Session,
    tenant: Tenant,
    user: User | None,
    scope: str,
    project: str | None = None,
    only: Only | None = None,
) -> Export:
    """Write a dataset package (folder + ZIP) of the clips in `scope` into <data>/exports/,
    optionally only one recording's and/or one speaker's."""
    require_writer(user)
    if scope not in SCOPES:
        raise UserError(f"scope must be one of {', '.join(SCOPES)}")
    proj = get_project(s, project or "default", tenant.slug)
    part, words = _only_label(s, proj, only)
    if not count_project_clips(s, proj, scope, only):
        raise UserError(
            {
                "eligible": "no clip is training-eligible yet: finish its review (and second listener)",
                "approved": "no clip is approved yet",
                "all": "the project has no clips yet",
            }[scope]
            + (f" (for {words})" if words else "")
        )
    stamp = datetime.now(UTC).strftime("%Y-%m-%d-%H%M%S")
    out = get_settings().data / "exports" / f"{tenant.slug}-{proj.name}-{scope}{part}-{stamp}"
    t0 = time.perf_counter()
    logger.info(
        "export %s started by %s (%s%s)",
        out.name,
        user.handle if user else "nobody",
        scope,
        f", {words}" if words else "",
    )
    export_package(s, out, proj.name, tenant.slug, scope, make_zip=True, only=only)
    exp = s.scalar(select(Export).where(Export.path == str(out.resolve())).order_by(Export.id.desc()))
    if exp is None:
        raise UserError("the export was written but not recorded")
    if get_settings().media_storage == "gcs":
        zipped = out.parent / f"{out.name}.zip"
        exp.summary = {**exp.summary, "gcs_uri": store_file(zipped, f"tenants/{tenant.id}/exports")}
        s.flush()
        publish_export_folder(s, tenant, exp.id)
    logger.info("export %s done: %d clips in %.0f s", out.name, exp.clip_count, time.perf_counter() - t0)
    return exp


def publish_export_folder(s: Session, tenant: Tenant, export_id: int) -> str:
    """Put an export's package in the bucket unpacked (manifest.jsonl, annotations/, audio/, ...),
    so a training job can be given its folder. Returns the folder's gs:// URI."""
    from ..core.media import store_tree

    exp = next((e for e in list_exports(s, tenant) if e.id == export_id), None)
    if exp is None:
        raise ClipNotFoundError(f"export {export_id} not found")
    if get_settings().media_storage != "gcs":
        raise UserError("media storage is local: there is no bucket to publish to")
    folder = Path(exp.path)
    if not (folder / "manifest.jsonl").is_file():
        raise UserError(f"the package folder of {folder.name} is no longer on this machine")
    uri = store_tree(folder, f"tenants/{tenant.id}/exports/packages")
    exp.summary = {**exp.summary, "gcs_folder": uri}
    s.flush()
    return uri


def export_playback(s: Session, tenant: Tenant, export_id: int) -> str | None:
    """Sign a persisted export only after checking tenant ownership."""
    from ..core.media import signed_url

    exp = next((e for e in list_exports(s, tenant) if e.id == export_id), None)
    if exp is None:
        raise ClipNotFoundError(f"export {export_id} not found")
    value = exp.summary.get("gcs_uri")
    return signed_url(str(value)) if value else None


def zip_path(s: Session, tenant: Tenant, export_id: int) -> Path:
    """The ZIP of an export of this tenant."""
    exp = next((e for e in list_exports(s, tenant) if e.id == export_id), None)
    if exp is None:
        raise ClipNotFoundError(f"export {export_id} not found")
    z = Path(exp.path).parent / f"{Path(exp.path).name}.zip"
    if not z.is_file():
        raise ClipNotFoundError(f"the ZIP of export {export_id} is no longer on this machine")
    return z


def project_settings(s: Session, tenant: Tenant, project: str | None = None) -> Project:
    return get_project(s, project or "default", tenant.slug)


def _owner_or_admin(user: User | None) -> None:
    from ..db.models import ADMIN, OWNER

    require_writer(user)
    if user is not None and user.role not in (OWNER, ADMIN):
        raise ForbiddenError(f"'{user.handle}' has the {user.role} role; only an owner or admin changes this")


def set_auto_approve(
    s: Session, tenant: Tenant, user: User | None, on: bool, project: str | None = None
) -> tuple[Project, int, dict[str, int]]:
    """Turn automatic approval on or off (owner or admin). Turning it on approves the project's
    untouched drafts at once, as the reviewer "auto". Returns the project, how many were approved,
    and why the rest were left for a person."""
    from ..dataset.auto import auto_approve_clips

    _owner_or_admin(user)
    proj = get_project(s, project or "default", tenant.slug)
    proj.auto_approve = on
    s.flush()
    logger.info(
        "%s: automatic approval %s by %s", proj.name, "on" if on else "off", user.handle if user else "-"
    )
    if not on:
        return proj, 0, {}
    approved, left = auto_approve_clips(s, project_clips(s, proj, "all"), tenant.id)
    return proj, approved, left


def set_second_listener(
    s: Session, tenant: Tenant, user: User | None, required: bool, project: str | None = None
) -> tuple[Project, int]:
    """Require (or waive) a second listener for expressive clips, and recheck every clip of the
    project. Only the owner or an admin decides it. Returns the project and clips that flipped."""
    from ..dataset.review import recheck

    _owner_or_admin(user)
    proj = get_project(s, project or "default", tenant.slug)
    proj.require_second_listener = required
    s.flush()
    clips = list(project_clips(s, proj, "all"))
    flipped = recheck(clips)
    s.flush()
    logger.info(
        "%s: second listener %s by %s; %d clips changed readiness",
        proj.name,
        "required" if required else "waived",
        user.handle if user else "-",
        flipped,
    )
    return proj, flipped
