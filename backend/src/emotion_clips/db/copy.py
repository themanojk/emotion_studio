"""Copy the whole database to another one (e.g. from the docker-compose Postgres to a managed
server): the schema is created there by the migrations, then every table is copied in foreign-key
order and the row counts are compared. The target must be empty, so nothing is ever overwritten."""

from __future__ import annotations

import logging
import os

from sqlalchemy import Engine, func, select, text

from ..core.settings import REPO_ROOT
from .models import Base
from .session import _engine, normalize_url, safe_url, upgrade

logger = logging.getLogger(__name__)
BATCH = 1000


class CopyError(RuntimeError):
    pass


def target_from_env(name: str) -> str:
    """The target URL from an environment variable or the repo's .env (so it is never typed on a
    command line or pasted into a chat)."""
    url = os.environ.get(name)
    if not url:
        env = REPO_ROOT / ".env"
        for line in env.read_text(encoding="utf-8").splitlines() if env.exists() else []:
            key, _, value = line.partition("=")
            if key.strip() == name:
                url = value.strip().strip('"').strip("'")
    if not url:
        raise CopyError(f"set {name}=postgresql+psycopg://user:password@host:5432/dbname in .env first")
    return normalize_url(url)


def counts(engine: Engine) -> dict[str, int]:
    with engine.connect() as c:
        return {
            t.name: c.scalar(select(func.count()).select_from(t)) or 0 for t in Base.metadata.sorted_tables
        }


def copy_database(source_url: str, target_url: str) -> dict[str, int]:
    """Copy every row from source to target. Returns rows per table. Raises CopyError if the
    target already holds data or the counts differ afterwards."""
    source_url, target_url = normalize_url(source_url), normalize_url(target_url)
    if source_url == target_url:
        raise CopyError("the target is the database in use")
    src, dst = _engine(source_url), _engine(target_url)
    logger.info("Creating the schema in %s", safe_url(target_url))
    upgrade(target_url)
    # the migrations seed the emotion categories; anything else means the target is in use
    existing = {t: n for t, n in counts(dst).items() if n and t != "categories"}
    if existing:
        raise CopyError(f"{safe_url(target_url)} is not empty ({existing}); use an empty database")
    tables = Base.metadata.sorted_tables
    with src.connect() as r, dst.begin() as w:
        if "categories" in (t.name for t in tables):
            w.execute(text("DELETE FROM categories"))
        for t in tables:
            # a column pointing into its own table (a merged speaker, a superseded clip) is filled
            # in after all the rows are there, whatever order they come in
            own = [c.name for c in t.c if any(fk.column.table is t for fk in c.foreign_keys)]
            later: list[dict[str, object]] = []
            rows = r.execute(select(t)).mappings()
            n = 0
            while chunk := rows.fetchmany(BATCH):
                batch = [dict(x) for x in chunk]
                for row in batch:
                    if own and any(row[c] is not None for c in own):
                        later.append({"_id": row["id"], **{c: row[c] for c in own}})
                        row.update(dict.fromkeys(own))
                w.execute(t.insert(), batch)
                n += len(batch)
            for row in later:
                w.execute(t.update().where(t.c.id == row["_id"]).values(**{c: row[c] for c in own}))
            logger.info("%-22s %6d rows", t.name, n)
        if dst.dialect.name == "postgresql":  # ids continue after the copied ones
            for t in tables:
                if "id" in t.c and t.c.id.autoincrement in (True, "auto") and t.c.id.type.python_type is int:
                    w.execute(
                        text(
                            f"SELECT setval(pg_get_serial_sequence('{t.name}', 'id'), "
                            f"COALESCE((SELECT MAX(id) FROM {t.name}), 0) + 1, false)"
                        )
                    )
    want, got = counts(src), counts(dst)
    if want != got:
        diff = {t: (want[t], got.get(t)) for t in want if want[t] != got.get(t)}
        raise CopyError(f"row counts differ after the copy: {diff}")
    return got
