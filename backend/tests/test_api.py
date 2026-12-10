"""API smoke tests against a migrated, seeded database."""

import pytest
from fastapi.testclient import TestClient

from emotion_clips.api import deps
from emotion_clips.api.main import create_app
from emotion_clips.db import session_scope
from emotion_clips.db.repo import add_source
from helpers import make_wav


@pytest.fixture
def client(url):
    app = create_app()

    def session():
        with session_scope(url) as s:
            yield s

    app.dependency_overrides[deps.get_session] = session
    return TestClient(app)


def test_health(client):
    r = client.get("/api/v1/health")
    assert r.status_code == 200 and r.json()["database"] is True


def test_stats_and_sources_are_per_tenant(client, url, tmp_path):
    with session_scope(url) as s:
        add_source(s, make_wav(tmp_path / "a.wav", seconds=120), tenant="littra")
    assert client.get("/api/v1/stats").json()["sources"] == 1
    assert client.get("/api/v1/stats", params={"tenant": "demo"}).json()["sources"] == 0
    [src] = client.get("/api/v1/sources").json()
    assert src["file_name"] == "a.wav" and src["duration_s"] == 120.0


def test_unknown_tenant_is_404(client):
    r = client.get("/api/v1/stats", params={"tenant": "nobody"})
    assert r.status_code == 404 and "db seed" in r.json()["detail"]
