"""Everyday database operations: projects, sources, categories, runs, dataset numbers."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import subprocess
from pathlib import Path

from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from .. import __version__
from ..core.categories import load_categories
from ..core.settings import get_settings
from .models import OWNER, Category, Project, Run, Source, Tenant, User, utcnow

logger = logging.getLogger(__name__)
DEFAULT_PROJECT = "default"


def file_sha256(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while b := f.read(chunk):
            h.update(b)
    return h.hexdigest()


class TenantNotFoundError(LookupError):
    pass


def get_tenant(s: Session, slug: str | None = None) -> Tenant:
    """The tenant by slug (default: settings.default_tenant). Run `emotion-clips db seed` to create it."""
    slug = slug or get_settings().default_tenant
    t = s.scalar(select(Tenant).where(Tenant.slug == slug))
    if t is None:
        raise TenantNotFoundError(f"Tenant '{slug}' does not exist. Run: emotion-clips db seed")
    return t


def acting_user(s: Session, tenant: Tenant) -> User | None:
    """Who the CLI and API act as until login exists: the tenant's first owner."""
    return s.scalar(
        select(User)
        .where(User.tenant_id == tenant.id, User.role == OWNER, User.is_active)
        .order_by(User.id)
        .limit(1)
    )


def get_project(s: Session, name: str = DEFAULT_PROJECT, tenant: str | None = None) -> Project:
    t = get_tenant(s, tenant)
    query = select(Project).where(Project.tenant_id == t.id, Project.name == name)
    p = s.scalar(query)
    if p is None:
        # Serialize creation only; existing-project reads must not wait behind a long import.
        s.execute(update(Tenant).where(Tenant.id == t.id).values(name=Tenant.name))
        p = s.scalar(query)
        if p is None:
            p = Project(tenant=t, name=name)
            s.add(p)
            s.flush()
            logger.info("Created project '%s' in tenant '%s'", name, t.slug)
    return p


def sync_categories(s: Session) -> list[str]:
    """Make the categories table match categories.yaml. Categories removed from the file are
    disabled, never deleted, because moments and clips still point at them."""
    cats = load_categories()
    changed = []
    for c in cats.values():
        row = s.get(Category, c.name) or Category(name=c.name)
        new = dict(
            label=c.label,
            family=c.family,
            detector=c.detector,
            classes=list(c.classes),
            tag=c.tag or None,
            threshold=c.threshold,
            min_length=c.min_length,
            enabled=c.enabled,
        )
        if any(getattr(row, k, None) != v for k, v in new.items()):
            for k, v in new.items():
                setattr(row, k, v)
            s.add(row)
            changed.append(c.name)
    for row in s.scalars(select(Category).where(Category.name.not_in(list(cats)))):
        if row.enabled:
            row.enabled = False
            changed.append(row.name)
    s.flush()
    return changed


def categories_hash() -> str:
    data = {
        k: {
            f: getattr(c, f)
            for f in ("family", "detector", "classes", "tag", "threshold", "min_length", "enabled")
        }
        for k, c in sorted(load_categories().items())
    }
    return hashlib.sha256(json.dumps(data, sort_keys=True, default=list).encode()).hexdigest()[:12]


def probe(path: Path) -> dict:
    """Duration and sample rate without decoding the whole file, where the format allows."""
    from ..pipeline.audio import foreign_container

    try:
        import soundfile as sf

        if foreign_container(path):
            raise ValueError("MP4/WebM audio: ask ffprobe")
        info = sf.info(str(path))
        return {"duration_s": round(info.frames / info.samplerate, 2), "sample_rate": int(info.samplerate)}
    except Exception:
        # libsndfile may not support the container/codec, including audio saved with an MP3 suffix.
        pass
    try:
        result = subprocess.run(
            [
                get_settings().ffprobe_binary,
                "-v",
                "error",
                "-select_streams",
                "a:0",
                "-show_entries",
                "format=duration:stream=duration,sample_rate,channels,codec_name",
                "-of",
                "json",
                str(path),
            ],
            check=True,
            capture_output=True,
            timeout=60,
        )
        metadata = json.loads(result.stdout)
        stream = metadata.get("streams", [{}])[0]
        duration = float(metadata.get("format", {}).get("duration") or stream.get("duration", 0))
        if not math.isfinite(duration) or duration <= 0:
            return {}
        return {
            "duration_s": round(duration, 2),
            "sample_rate": int(stream["sample_rate"]),
            "channels": int(stream["channels"]),
            "codec": stream.get("codec_name"),
        }
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, IndexError):
        logger.warning("Could not read audio metadata for %s", path.name)
        return {}


def lock_project(s: Session, project_id: int) -> None:
    """Serialize source/clip allocation for a project until commit or rollback."""
    s.execute(update(Project).where(Project.id == project_id).values(name=Project.name))


def lock_key(s: Session, key: str, project_id: int) -> None:
    """Serialize work on one thing of a project (e.g. one YouTube video) until commit or rollback,
    without holding up anything else. SQLite has one writer at a time anyway: there it is the
    project lock."""
    if s.get_bind().dialect.name == "postgresql":
        s.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": key})
    else:
        lock_project(s, project_id)


def next_source_seq(s: Session, project_id: int) -> int:
    return (s.scalar(select(func.max(Source.seq)).where(Source.project_id == project_id)) or 0) + 1


def add_source(
    s: Session,
    path: Path,
    project: str = DEFAULT_PROJECT,
    licence_note: str = "own recording",
    num_speakers: int | None = None,
    tenant: str | None = None,
) -> tuple[Source, bool]:
    """Register a recording in a project. Returns (source, created). The same audio added again
    (even renamed or moved) is recognised by its hash; its path is updated."""
    path = Path(path).expanduser().resolve()
    digest = file_sha256(path)
    proj = get_project(s, project, tenant)
    lock_project(s, proj.id)
    src = s.scalar(select(Source).where(Source.project_id == proj.id, Source.sha256 == digest))
    if src is not None:
        if src.path != str(path):
            logger.info("Source #%s seen at a new path: %s", src.id, path)
        if not (src.path or "").startswith("gs://"):
            src.path = str(path)
        return src, False
    src = Source(
        project=proj,
        seq=next_source_seq(s, proj.id),
        sha256=digest,
        path=str(path),
        file_name=path.name,
        size_bytes=path.stat().st_size,
        licence_note=licence_note,
        num_speakers=num_speakers,
        **probe(path),
    )
    s.add(src)
    s.flush()
    logger.info("Added source #%s %s (%s s)", src.id, src.file_name, src.duration_s)
    return src, True


def start_run(
    s: Session,
    kind: str,
    source: Source | None = None,
    params: dict | None = None,
    models: dict | None = None,
) -> Run:
    run = Run(
        kind=kind,
        source_id=source.id if source else None,
        params=params or {},
        versions={"app": __version__, "categories": categories_hash(), **(models or {})},
    )
    s.add(run)
    s.flush()
    return run


def finish_run(run: Run, error: str | None = None) -> None:
    run.status = "failed" if error else "done"
    run.error = error
    run.finished_at = utcnow()


def dataset_summary(s: Session, project: str | None = None, tenant: str | None = None) -> dict:
    """Dataset numbers for a tenant (optionally one project); see dataset/report.py."""
    from ..dataset.report import summary

    return summary(s, project, tenant)


SEED_TENANTS = [
    {
        "slug": "littra",
        "name": "Littra",
        "users": [
            {"email": "mk@littra.local", "name": "Mk", "role": "owner", "handle": "rev-mk"},
            {
                "email": "annotator1@littra.local",
                "name": "Annotator One",
                "role": "annotator",
                "handle": "rev-a1",
            },
            {
                "email": "annotator2@littra.local",
                "name": "Annotator Two",
                "role": "annotator",
                "handle": "rev-a2",
            },
            {
                "email": "viewer@littra.local",
                "name": "Producer (read only)",
                "role": "viewer",
                "handle": "rev-v1",
            },
        ],
    },
    {
        "slug": "demo",
        "name": "Demo Studio",
        "users": [
            {"email": "owner@demo.local", "name": "Demo Owner", "role": "owner", "handle": "demo-owner"},
            {
                "email": "annotator@demo.local",
                "name": "Demo Annotator",
                "role": "annotator",
                "handle": "demo-a1",
            },
        ],
    },
]


def seed(s: Session) -> dict[str, int]:
    """Create the seed tenants, their users and a default project each. Safe to run again:
    existing rows are left as they are."""
    made = {"tenants": 0, "users": 0, "projects": 0}
    for spec in SEED_TENANTS:
        t = s.scalar(select(Tenant).where(Tenant.slug == spec["slug"]))
        if t is None:
            t = Tenant(slug=spec["slug"], name=spec["name"])
            s.add(t)
            s.flush()
            made["tenants"] += 1
        for u in spec["users"]:
            row = s.scalar(select(User).where(User.tenant_id == t.id, User.email == u["email"]))
            if row is None:
                s.add(User(tenant_id=t.id, **u))
                made["users"] += 1
            elif row.handle is None:
                row.handle = u["handle"]
        if (
            s.scalar(select(Project).where(Project.tenant_id == t.id, Project.name == DEFAULT_PROJECT))
            is None
        ):
            s.add(Project(tenant_id=t.id, name=DEFAULT_PROJECT))
            made["projects"] += 1
    s.flush()
    logger.info("Seed: %(tenants)s tenants, %(users)s users, %(projects)s projects created", made)
    return made
