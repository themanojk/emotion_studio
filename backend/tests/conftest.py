"""Shared fixtures. DB tests run on SQLite by default; set EMOTION_CLIPS_TEST_PG to the URL of an
empty, throwaway Postgres database to run them there (each test gets its own schema)."""

import os
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from emotion_clips.api import deps
from emotion_clips.api.main import create_app
from emotion_clips.core.settings import get_settings
from emotion_clips.db import session_scope, upgrade
from emotion_clips.db.repo import seed, sync_categories
from emotion_clips.db.session import connect


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    """Every test writes clips, logs and packages into its own data folder, never the repo's."""
    monkeypatch.setenv("EMOTION_CLIPS_MEDIA_STORAGE", "local")
    monkeypatch.setenv("EMOTION_CLIPS_RUNPOD_API_KEY", "")
    monkeypatch.setenv("EMOTION_CLIPS_RUNPOD_GPU_CANDIDATES", "[]")
    d = tmp_path / "data"
    monkeypatch.setenv("EMOTION_CLIPS_DATA_DIR", str(d))
    # and never the real database from .env: a test that uses the default gets a throwaway one
    monkeypatch.setenv("EMOTION_CLIPS_DB", f"sqlite:///{tmp_path / 'default.db'}")
    get_settings.cache_clear()
    yield d
    get_settings.cache_clear()


@pytest.fixture
def url(tmp_path):
    pg = os.environ.get("EMOTION_CLIPS_TEST_PG")
    if pg:
        schema = "t_" + uuid.uuid4().hex[:10]
        admin = create_engine(pg)
        with admin.begin() as c:
            c.execute(text(f"CREATE SCHEMA {schema}"))
        admin.dispose()
        sep = "&" if "?" in pg else "?"
        u = f"{pg}{sep}options=-csearch_path%3D{schema}"
    else:
        u = f"sqlite:///{tmp_path / 'test.db'}"
    upgrade(u)
    with session_scope(u) as s:
        seed(s)
        sync_categories(s)
    yield u
    # each test has its own database: close its connections, or a long Postgres run runs out
    connect(u).dispose()


@pytest.fixture
def client(url):
    """The API on the test database."""
    app = create_app()

    def session():
        with session_scope(url) as s:
            yield s

    app.dependency_overrides[deps.get_session] = session
    return TestClient(app)
