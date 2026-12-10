"""Recordings in and datasets out: uploads into data/sources/, and dataset packages (the
reference-package format) into data/exports/, listed and downloadable from the app."""

from __future__ import annotations

import logging
import re
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.errors import UserError
from ..core.settings import get_settings
from ..dataset.package import SCOPES, Only, export_package, project_clips
from ..db.models import Export, Project, Source, Tenant, User
from ..db.repo import add_source, file_sha256, get_project
from ..pipeline.audio import AUDIO_EXTS
from .clips import ClipNotFoundError, ForbiddenError, apply_source_rights, require_writer

logger = logging.getLogger(__name__)

SAFE = re.compile(r"[^A-Za-z0-9._ -]+")


class UploadError(UserError):
    pass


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
) -> tuple[Source, bool]:
    """Copy an uploaded recording into <data>/sources/ and register it. The same audio uploaded
    again is recognised by its hash and not added twice. Returns (source, created)."""
    require_writer(user)
    name = _safe_name(file_name)
    if Path(name).suffix.lower() not in AUDIO_EXTS:
        raise UploadError(f"{name}: not an audio file ({', '.join(sorted(AUDIO_EXTS))})")
    folder = get_settings().data / "sources"
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / f".upload-{datetime.now(UTC):%Y%m%d%H%M%S%f}-{name}"
    try:
        with tmp.open("wb") as f:
            shutil.copyfileobj(stream, f, length=1 << 20)
        if tmp.stat().st_size == 0:
            raise UploadError(f"{name} is empty")
        dest = folder / name
        if dest.exists() and file_sha256(dest) != file_sha256(tmp):
            dest = folder / f"{dest.stem}-{datetime.now(UTC):%Y%m%d-%H%M%S}{dest.suffix}"
        tmp.replace(dest)
    finally:
        tmp.unlink(missing_ok=True)
    proj = get_project(s, project or "default", tenant.slug)
    src, created = add_source(s, dest, proj.name, tenant=tenant.slug)
    if permission and src.rights_status != "approved":
        # the uploader confirms, for this recording, that it may be used for TTS training
        apply_source_rights(s, tenant, src, user, "approved", evidence_ref or None, None, None)
    logger.info("Upload %s -> source #%s (%s)", name, src.id, "new" if created else "already known")
    return src, created


def scope_counts(
    s: Session, tenant: Tenant, project: str | None = None, only: Only | None = None
) -> dict[str, int]:
    """How many clips each export scope would hold (of one recording / speaker if `only`)."""
    proj = get_project(s, project or "default", tenant.slug)
    return {scope: len(project_clips(s, proj, scope, only)) for scope in SCOPES}


def blocking(s: Session, tenant: Tenant, project: str | None = None) -> dict[str, int]:
    """Why approved clips are not training-ready yet: {open gate: how many clips it holds back}."""
    from collections import Counter

    from ..dataset.review import problems

    proj = get_project(s, project or "default", tenant.slug)
    held = Counter[str]()
    for c in project_clips(s, proj, "approved"):
        if not c.training_eligible:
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
    from ..db.models import Speaker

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
    if not project_clips(s, proj, scope, only):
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
    export_package(s, out, proj.name, tenant.slug, scope, make_zip=True, only=only)
    exp = s.scalar(select(Export).where(Export.path == str(out.resolve())).order_by(Export.id.desc()))
    if exp is None:
        raise UserError("the export was written but not recorded")
    return exp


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
