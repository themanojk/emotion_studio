"""Routes for /api/v1. Each group grows into its own module as it gains endpoints."""

from __future__ import annotations

import logging

from fastapi import APIRouter
from sqlalchemy import select, text

from .. import __version__
from ..db import Project, Source
from ..db.repo import dataset_summary
from . import auth
from .deps import SessionDep
from .schemas import Dashboard, DatasetStats, Health, SourceOut, SourceProgress

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1")


@router.get("/health", response_model=Health, tags=["system"])
def health(s: SessionDep) -> Health:
    """Liveness plus a database round trip."""
    try:
        s.execute(text("SELECT 1"))
        db_ok = True
    except Exception:
        logger.exception("Health check: database unreachable")
        db_ok = False
    return Health(status="ok" if db_ok else "degraded", database=db_ok, version=__version__)


@router.get("/stats", response_model=DatasetStats, tags=["dataset"])
def stats(s: SessionDep, project: str | None = None, tenant: str | None = None) -> DatasetStats:
    """Raw, candidate, approved and unreviewed hours; reviewed hours per delivery label, speaker, language."""
    return DatasetStats.model_validate(dataset_summary(s, project, auth.tenant(s, tenant).slug))


@router.get("/dashboard", response_model=Dashboard, tags=["dataset"])
def dashboard(s: SessionDep, project: str | None = None, tenant: str | None = None) -> Dashboard:
    """Progress per recording and speaker, emotion found, reviewers, daily activity, recent jobs."""
    from ..services.dashboard import overview

    return Dashboard.model_validate(overview(s, auth.tenant(s, tenant), project))


@router.get("/sources", response_model=list[SourceOut], tags=["sources"])
def list_sources(s: SessionDep, tenant: str | None = None) -> list[SourceOut]:
    """Recordings of the tenant, newest first."""
    t = auth.tenant(s, tenant)
    from ..services.moments import source_progress

    rows = list(
        s.scalars(select(Source).join(Project).where(Project.tenant_id == t.id).order_by(Source.id.desc()))
    )
    from ..services.analysis import is_analysed

    progress = source_progress(s, [r.id for r in rows])
    return [
        SourceOut.model_validate(r).model_copy(
            update={"progress": SourceProgress(**progress[r.id], analysed=is_analysed(r))}
        )
        for r in rows
    ]
