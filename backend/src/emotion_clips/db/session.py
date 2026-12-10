"""Engine, sessions and migrations."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session, sessionmaker

from ..core.settings import get_settings

if TYPE_CHECKING:
    from alembic.config import Config

logger = logging.getLogger(__name__)
MIGRATIONS = Path(__file__).resolve().parent / "migrations"


def db_url() -> str:
    return get_settings().db


def safe_url(url: str | None = None) -> str:
    """The URL without its password, for logs and messages."""
    return make_url(url or db_url()).render_as_string(hide_password=True)


def connect(url: str | None = None) -> Engine:
    """The engine for a URL (default: the configured one), one per URL. The default is resolved
    on every call, so a changed setting is followed rather than the first one kept forever."""
    return _engine(url or db_url())


@cache
def _engine(url: str) -> Engine:
    if url.startswith("sqlite:///"):
        Path(url[len("sqlite:///") :]).parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(url, pool_pre_ping=True)
    if engine.dialect.name == "sqlite":  # tests only

        @event.listens_for(engine, "connect")
        def _pragmas(conn: Any, _: Any) -> None:
            cur = conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.close()

    logger.debug("Database engine for %s", safe_url(url))
    return engine


@contextmanager
def session_scope(url: str | None = None) -> Iterator[Session]:
    """A session that commits on success and rolls back on error."""
    s: Session = sessionmaker(bind=connect(url), expire_on_commit=False)()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def alembic_config(url: str | None = None) -> Config:
    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS))
    cfg.set_main_option("sqlalchemy.url", (url or db_url()).replace("%", "%%"))  # configparser escaping
    return cfg


def upgrade(url: str | None = None, revision: str = "head") -> None:
    """Create the database schema or bring it to the latest migration."""
    from alembic import command

    logger.debug("Migrating %s to %s", safe_url(url), revision)
    command.upgrade(alembic_config(url), revision)
