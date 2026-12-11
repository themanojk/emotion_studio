"""Upgrade the actually deployed 0006 branch while retaining its existing project setting."""

from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, select, text

from emotion_clips.db import session_scope
from emotion_clips.db.models import Project, Source
from emotion_clips.db.repo import seed
from emotion_clips.db.session import alembic_config, connect, upgrade


def test_upgrade_from_deployed_0006_keeps_existing_data(url):
    # The shared fixture creates a separate database/schema; this never touches configured data.
    command.downgrade(alembic_config(url), "0006")
    with connect(url).begin() as connection:
        connection.execute(text("UPDATE projects SET auto_approve = true WHERE id = 1"))
        connection.execute(
            text("""
            INSERT INTO sources (project_id, seq, sha256, file_name, licence_note, added_at)
            VALUES (1, 1, :hash, 'existing.wav', 'existing evidence', CURRENT_TIMESTAMP)
        """),
            {"hash": "a" * 64},
        )
    upgrade(url)
    with session_scope(url) as session:
        assert session.get_one(Project, 1).auto_approve is True
        source = session.scalar(select(Source))
        assert source.file_name == "existing.wav" and source.licence_note == "existing evidence"
        assert source.normalized_sha256 is None and source.youtube_video_id is None
        assert (
            session.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
            == ScriptDirectory.from_config(alembic_config(url)).get_current_head()
        )
    assert {"snippet_uri", "snippet_key"} <= {c["name"] for c in inspect(connect(url)).get_columns("moments")}


def test_fresh_database_has_preserved_setting_disabled_by_default(tmp_path):
    url = f"sqlite:///{tmp_path / 'fresh.db'}"
    upgrade(url)
    with session_scope(url) as session:
        seed(session)
        assert all(project.auto_approve is False for project in session.scalars(select(Project)))


def test_deployed_spot_check_upgrade_preserves_flag(url, tmp_path):
    from emotion_clips.db.models import Clip
    from test_package import built

    built(url, tmp_path)
    command.downgrade(alembic_config(url), "0007")
    with connect(url).begin() as connection:
        connection.execute(text("UPDATE clips SET spot_check = true"))
    upgrade(url)
    with session_scope(url) as session:
        assert all(clip.spot_check is True for clip in session.scalars(select(Clip)))
        assert all(not source.upload_speakers for source in session.scalars(select(Source)))
