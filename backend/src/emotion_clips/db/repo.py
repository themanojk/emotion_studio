"""Everyday database operations: projects, sources, categories, runs, dataset numbers."""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from .. import __version__
from ..core.categories import load_categories
from ..core.settings import get_settings
from .models import KEPT, OWNER, Category, Clip, Moment, Project, Run, Source, Speaker, Tenant, User, utcnow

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
    p = s.scalar(select(Project).where(Project.tenant_id == t.id, Project.name == name))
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
    try:
        import soundfile as sf

        info = sf.info(str(path))
        return {"duration_s": round(info.frames / info.samplerate, 2), "sample_rate": int(info.samplerate)}
    except Exception:  # mp3/m4a on older libsndfile: filled in on first decode
        return {}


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
    src = s.scalar(select(Source).where(Source.project_id == proj.id, Source.sha256 == digest))
    if src is not None:
        if src.path != str(path):
            logger.info("Source #%s seen at a new path: %s", src.id, path)
        src.path = str(path)
        return src, False
    src = Source(
        project=proj,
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
    """Kept clips and minutes per emotion and per emotion x speaker, recorded audio, and
    where the moments stand (accepted / rejected / waiting for review)."""
    t = get_tenant(s, tenant)

    def scoped(q: Any, model: Any) -> Any:
        q = q.join(Source, model.source_id == Source.id).join(Project).where(Project.tenant_id == t.id)
        return q.where(Project.name == project) if project else q

    spk = func.coalesce(Speaker.name, Speaker.key, "unknown")
    rows = s.execute(
        scoped(
            select(Clip.emotion, spk.label("speaker"), func.count(Clip.id), func.sum(Clip.duration_s))
            .outerjoin(Speaker, Clip.speaker_id == Speaker.id)
            .where(Clip.status == KEPT)
            .group_by(Clip.emotion, spk)
            .order_by(Clip.emotion, spk),
            Clip,
        )
    ).all()
    by_emotion: dict[str, dict] = {}
    for emotion, speaker, n, secs in rows:
        e = by_emotion.setdefault(emotion, {"clips": 0, "minutes": 0.0, "speakers": {}})
        e["clips"] += n
        e["minutes"] = round(e["minutes"] + (secs or 0) / 60, 2)
        e["speakers"][speaker] = {"clips": n, "minutes": round((secs or 0) / 60, 2)}
    moments = s.execute(
        scoped(
            select(Moment.category, Moment.decision, func.count(Moment.id)).group_by(
                Moment.category, Moment.decision
            ),
            Moment,
        )
    ).all()
    decisions: dict[str, dict] = {}
    for cat, dec, n in moments:
        decisions.setdefault(cat, {})[dec] = n
    srcq = select(
        func.count(Source.id),
        func.sum(Source.duration_s),
        func.sum(case((Source.duration_s.is_(None), 1), else_=0)),
    )
    srcq = srcq.join(Project).where(Project.tenant_id == t.id)
    if project:
        srcq = srcq.where(Project.name == project)
    n_src, src_secs, unknown = s.execute(srcq).one()
    return {
        "sources": n_src or 0,
        "source_minutes": round((src_secs or 0) / 60, 1),
        "sources_without_duration": unknown or 0,
        "clips": sum(e["clips"] for e in by_emotion.values()),
        "clip_minutes": round(sum(e["minutes"] for e in by_emotion.values()), 2),
        "by_emotion": by_emotion,
        "moments": decisions,
    }


SEED_TENANTS = [
    {
        "slug": "littra",
        "name": "Littra",
        "users": [
            {"email": "mk@littra.local", "name": "Mk", "role": "owner"},
            {"email": "annotator1@littra.local", "name": "Annotator One", "role": "annotator"},
            {"email": "annotator2@littra.local", "name": "Annotator Two", "role": "annotator"},
            {"email": "viewer@littra.local", "name": "Producer (read only)", "role": "viewer"},
        ],
    },
    {
        "slug": "demo",
        "name": "Demo Studio",
        "users": [
            {"email": "owner@demo.local", "name": "Demo Owner", "role": "owner"},
            {"email": "annotator@demo.local", "name": "Demo Annotator", "role": "annotator"},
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
            if s.scalar(select(User).where(User.tenant_id == t.id, User.email == u["email"])) is None:
                s.add(User(tenant_id=t.id, **u))
                made["users"] += 1
        if (
            s.scalar(select(Project).where(Project.tenant_id == t.id, Project.name == DEFAULT_PROJECT))
            is None
        ):
            s.add(Project(tenant_id=t.id, name=DEFAULT_PROJECT))
            made["projects"] += 1
    s.flush()
    logger.info("Seed: %(tenants)s tenants, %(users)s users, %(projects)s projects created", made)
    return made
