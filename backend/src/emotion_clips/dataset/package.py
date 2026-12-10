"""Export the database as a dataset package, and import a package back into it.

Package layout (same as data/reference-package):

    manifest.jsonl              one record per line
    annotations/<n>.json        the same record, indented
    audio/<n>-24k.wav           derived training audio
    audio/<n>-archive.flac      native-format extract
    field-contract.json         copied from config/dataset/
    collection-rules.txt        copied from config/dataset/
    index.html                  listen to and read every clip
"""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session, selectinload

from ..core.errors import UserError
from ..core.settings import get_settings
from ..db.models import Clip, Export, Project, Source
from ..db.repo import get_project, next_source_seq
from . import page
from .audio import sha256_file
from .auto import AUTO_APPROVED_NOTE, AUTO_HANDLE
from .contract import SECOND_LISTENER_WAIVED, validate
from .records import apply_record, package_paths, to_record
from .report import summary

logger = logging.getLogger(__name__)

SCOPES = ("all", "approved", "eligible")


class PackageError(UserError, ValueError):
    pass


def library_dir(project: Project) -> Path:
    return get_settings().library / project.tenant.slug / project.name


def data_rel(p: Path) -> str:
    """Store paths relative to the data folder, so it can move."""
    try:
        return p.resolve().relative_to(get_settings().data.resolve()).as_posix()
    except ValueError:
        return str(p.resolve())


def data_abs(rel: str) -> Path:
    from ..core.media import local_media

    return local_media(rel)


def _fetch_media(clips: list[Clip]) -> None:
    """Bring clips' audio from the bucket into the local cache side by side: one by one, a
    thousand clips is two thousand downloads in a row."""
    from ..core.media import local_media

    remote = [p for c in clips for p in (c.wav_path, c.archive_path) if p and p.startswith("gs://")]
    if remote:
        with ThreadPoolExecutor(max_workers=16) as pool:
            list(pool.map(local_media, remote))


def _dump(rec: dict[str, Any], indent: int | None = None) -> str:
    return json.dumps(rec, ensure_ascii=False, indent=indent)


@dataclass(frozen=True)
class Only:
    """Export only part of a project: one recording and/or one speaker."""

    source_id: int | None = None
    speaker_id: int | None = None

    def __bool__(self) -> bool:
        return self.source_id is not None or self.speaker_id is not None


def project_clips(s: Session, project: Project, scope: str = "all", only: Only | None = None) -> list[Clip]:
    q = _scoped(project, scope, only).options(selectinload(Clip.spans), selectinload(Clip.source))
    return list(s.scalars(q.order_by(Source.seq, Clip.seq)))


def count_project_clips(s: Session, project: Project, scope: str = "all", only: Only | None = None) -> int:
    """How many clips `project_clips` would return, counted by the database."""
    sub = _scoped(project, scope, only).with_only_columns(Clip.id).subquery()
    return int(s.scalar(select(func.count()).select_from(sub)) or 0)


def _scoped(project: Project, scope: str, only: Only | None) -> Select[Clip]:
    q = select(Clip).join(Source).where(Source.project_id == project.id, Clip.is_current)
    if scope == "approved":
        q = q.where(Clip.review_status == "approved")
    elif scope == "eligible":
        q = q.where(Clip.training_eligible)
    if only and only.source_id is not None:
        q = q.where(Clip.source_id == only.source_id)
    if only and only.speaker_id is not None:
        q = q.where(Clip.speaker_id == only.speaker_id)
    return q


@dataclass
class ExportResult:
    path: Path
    clips: int
    minutes: float
    problems: dict[str, list[str]] = field(default_factory=dict)
    zip_path: Path | None = None


def export_package(
    s: Session,
    out: Path,
    project: str = "default",
    tenant: str | None = None,
    scope: str = "all",
    make_zip: bool = True,
    title: str | None = None,
    only: Only | None = None,
) -> ExportResult:
    """Write every current clip of a project (or only approved / training-eligible ones).
    Refuses to write a package with invalid records or audio that no longer matches its checksum."""
    if scope not in SCOPES:
        raise PackageError(f"scope must be one of {SCOPES}")
    proj = get_project(s, project, tenant)
    clips = project_clips(s, proj, scope, only)
    _fetch_media(clips)
    records, problems = [], {}
    for c in clips:
        rec = to_record(c)
        errs = validate(rec, proj.require_second_listener)
        for path, want in ((c.wav_path, c.wav_sha256), (c.archive_path, c.archive_sha256)):
            if path is None:
                continue
            f = data_abs(path)
            if not f.exists():
                errs.append(f"audio file missing: {f}")
            elif sha256_file(f) != want:
                errs.append(f"audio file changed since it was recorded: {f}")
        if errs:
            problems[rec["display_number"]] = errs
        records.append((c, rec))
    if problems:
        raise PackageError(
            f"{len(problems)} record(s) failed checks: "
            + "; ".join(f"{k}: {', '.join(v)}" for k, v in list(problems.items())[:5])
        )
    out = out.expanduser().resolve()
    if out.exists() and any(out.iterdir()):
        raise PackageError(f"{out} is not empty; choose a new folder")
    (out / "annotations").mkdir(parents=True, exist_ok=True)
    (out / "audio").mkdir(exist_ok=True)
    with (out / "manifest.jsonl").open("w", encoding="utf-8") as mf:
        for c, rec in records:
            d = rec["display_number"]
            mf.write(_dump(rec) + "\n")
            (out / "annotations" / f"{d}.json").write_text(_dump(rec, 2) + "\n", encoding="utf-8")
            shutil.copyfile(data_abs(c.wav_path), out / rec["audio"]["path"])
            if c.archive_path and rec["audio"]["archive"]:
                shutil.copyfile(data_abs(c.archive_path), out / rec["audio"]["archive"]["path"])
    contract = get_settings().contract_dir
    shutil.copyfile(contract / "field-contract.json", out / "field-contract.json")
    rules = (contract / "collection-rules.txt").read_text(encoding="utf-8")
    if not proj.require_second_listener:
        rules = rules.rstrip("\n") + SECOND_LISTENER_WAIVED
    if any(rec["review"]["reviewer"] == AUTO_HANDLE for _, rec in records):
        rules = rules.rstrip("\n") + AUTO_APPROVED_NOTE.format(handle=AUTO_HANDLE)
    (out / "collection-rules.txt").write_text(rules, encoding="utf-8")
    stats = summary(s, proj.name, proj.tenant.slug)
    zip_name = f"{out.name}.zip" if make_zip else None
    headline = {
        k: stats[k]
        for k in (
            "raw_source_hours",
            "candidate_hours",
            "approved_hours",
            "unreviewed_hours",
            "training_eligible_hours",
        )
    }
    (out / "index.html").write_text(
        page.render(
            title or f"{proj.tenant.name} · {proj.name} dataset",
            [r for _, r in records],
            headline,
            rules,
            zip_name,
        ),
        encoding="utf-8",
    )
    zip_path = None
    if make_zip:
        zip_path = out.parent / f"{out.name}.zip"
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
            for f in sorted(out.rglob("*")):
                if f.is_file():
                    z.write(f, f.relative_to(out).as_posix())
    minutes = round(sum(c.duration_s for c, _ in records) / 60, 2)
    s.add(
        Export(
            project_id=proj.id,
            path=str(out),
            clip_count=len(records),
            minutes=minutes,
            schema_version=records[0][1]["schema_version"] if records else None,
            manifest_sha256=hashlib.sha256((out / "manifest.jsonl").read_bytes()).hexdigest(),
            summary={
                "scope": scope,
                **({"source_id": only.source_id, "speaker_id": only.speaker_id} if only else {}),
                **headline,
            },
        )
    )
    s.flush()
    logger.info("Exported %d clips (%.1f min) to %s", len(records), minutes, out)
    return ExportResult(out, len(records), minutes, zip_path=zip_path)


def _next_clip_seq(s: Session, source_id: int) -> int:
    return (s.scalar(select(func.max(Clip.seq)).where(Clip.source_id == source_id)) or 0) + 1


def import_package(
    s: Session, folder: Path, project: str = "default", tenant: str | None = None
) -> dict[str, int]:
    """Load a package's records and audio into a project. Records already present (same clip_id)
    are updated in place. Display numbers are kept where they are free in this project."""
    folder = folder.expanduser().resolve()
    manifest = folder / "manifest.jsonl"
    if not manifest.exists():
        raise PackageError(f"no manifest.jsonl in {folder}")
    proj = get_project(s, project, tenant)
    lib = library_dir(proj)
    counts = {"records": 0, "new": 0, "updated": 0, "sources": 0}
    for n, line in enumerate(manifest.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        rec = json.loads(line)
        errs = validate(rec, proj.require_second_listener)
        if errs:
            raise PackageError(f"manifest line {n} ({rec.get('display_number')}): {'; '.join(errs)}")
        for p, want in [(rec["audio"]["path"], rec["audio"]["sha256"])] + (
            [(rec["audio"]["archive"]["path"], rec["audio"]["archive"]["sha256"])]
            if rec["audio"]["archive"]
            else []
        ):
            if sha256_file(folder / p) != want:
                raise PackageError(f"{p}: checksum does not match the manifest")
        src_seq, clip_seq = (int(x) for x in rec["display_number"].split("-"))
        sha = rec["source"]["sha256"]
        src = s.scalar(select(Source).where(Source.project_id == proj.id, Source.sha256 == sha))
        if src is None:
            taken = s.scalar(select(Source.id).where(Source.project_id == proj.id, Source.seq == src_seq))
            src = Source(
                project=proj,
                seq=src_seq if taken is None else next_source_seq(s, proj.id),
                sha256=sha,
                path=None,
                file_name=rec["source"]["file_name"],
                licence_note="imported package",
            )
            s.add(src)
            s.flush()
            counts["sources"] += 1
        c = s.scalar(select(Clip).where(Clip.source_id == src.id, Clip.uid == rec["clip_id"]))
        if c is None:
            taken = s.scalar(select(Clip.id).where(Clip.source_id == src.id, Clip.seq == clip_seq))
            c = Clip(source=src, seq=clip_seq if taken is None else _next_clip_seq(s, src.id))
            s.add(c)
            counts["new"] += 1
        else:
            counts["updated"] += 1
        # audio first: the row is complete only once its files are in the library
        wav_rel, archive_rel = package_paths(f"{src.seq}-{c.seq}")
        dest = lib / wav_rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(folder / rec["audio"]["path"], dest)
        c.wav_path = data_rel(dest)
        if rec["audio"]["archive"]:
            adest = lib / archive_rel
            shutil.copyfile(folder / rec["audio"]["archive"]["path"], adest)
            c.archive_path = data_rel(adest)
        with s.no_autoflush:
            apply_record(s, c, rec, proj.tenant_id)
        s.flush()
        counts["records"] += 1
    s.flush()
    logger.info(
        "Imported %(records)d records (%(new)d new, %(updated)d updated, %(sources)d new sources)", counts
    )
    return counts
