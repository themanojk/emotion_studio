"""Shared fixtures. DB tests run on SQLite by default; set EMOTION_CLIPS_TEST_PG to the URL of an
empty, throwaway Postgres database to run them there (each test gets its own schema)."""

import os
import uuid

import pytest
from sqlalchemy import create_engine, text

from emotion_clips.db import session_scope, upgrade
from emotion_clips.db.repo import seed, sync_categories


@pytest.fixture
def url(tmp_path):
    pg = os.environ.get("EMOTION_CLIPS_TEST_PG")
    if pg:
        schema = "t_" + uuid.uuid4().hex[:10]
        with create_engine(pg).begin() as c:
            c.execute(text(f"CREATE SCHEMA {schema}"))
        sep = "&" if "?" in pg else "?"
        u = f"{pg}{sep}options=-csearch_path%3D{schema}"
    else:
        u = f"sqlite:///{tmp_path / 'test.db'}"
    upgrade(u)
    with session_scope(u) as s:
        seed(s)
        sync_categories(s)
    return u
