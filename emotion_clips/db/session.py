"""Engine, sessions and migrations."""
from __future__ import annotations

import os
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

ROOT = Path(os.environ.get("EMOTION_CLIPS_HOME") or Path(__file__).resolve().parents[2])
DATA = ROOT / "data"
MIGRATIONS = Path(__file__).resolve().parent / "migrations"


DEFAULT_URL = "postgresql+psycopg://emotion:emotion@127.0.0.1:5433/emotion_clips"   # docker-compose.yml


def _from_env_file(key: str) -> str | None:
    f = ROOT / ".env"
    if f.exists():
        for line in f.read_text(encoding="utf-8", errors="ignore").splitlines():
            k, _, v = line.partition("=")
            if k.strip().removeprefix("export ").strip() == key and v.strip():
                return v.strip().strip("'\"")
    return None


def db_url() -> str:
    """EMOTION_CLIPS_DB from the environment or .env, else the docker-compose Postgres."""
    return os.environ.get("EMOTION_CLIPS_DB") or _from_env_file("EMOTION_CLIPS_DB") or DEFAULT_URL


@lru_cache(maxsize=None)
def connect(url: str | None = None) -> Engine:
    url = url or db_url()
    if url.startswith("sqlite:///"):
        Path(url[len("sqlite:///"):]).parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(url, future=True)
    if engine.dialect.name == "sqlite":
        @event.listens_for(engine, "connect")
        def _pragmas(conn, _):   # tests only: foreign keys on, WAL
            cur = conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA busy_timeout=10000")
            cur.close()
    return engine


@contextmanager
def session_scope(url: str | None = None):
    """Commit on success, roll back on error."""
    s: Session = sessionmaker(bind=connect(url), expire_on_commit=False)()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def alembic_config(url: str | None = None):
    from alembic.config import Config
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS))
    cfg.set_main_option("sqlalchemy.url", (url or db_url()).replace("%", "%%"))   # configparser escaping
    return cfg


def upgrade(url: str | None = None, revision: str = "head") -> None:
    """Create the database or bring it to the latest schema."""
    from alembic import command
    command.upgrade(alembic_config(url), revision)
