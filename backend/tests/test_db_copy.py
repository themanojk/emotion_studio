"""Copying the whole database to a new, empty one: every row, ids continuing, never over data."""

import pytest
from sqlalchemy import select

from emotion_clips.db import Clip, session_scope
from emotion_clips.db.copy import CopyError, copy_database, counts, target_from_env
from emotion_clips.db.models import Speaker
from emotion_clips.db.session import _engine
from test_package import approve_fully, built


def test_copy_everything_then_refuse_to_overwrite(url, tmp_path, monkeypatch):
    built(url, tmp_path)
    with session_scope(url) as s:
        approve_fully(s, s.scalar(select(Clip).where(Clip.seq == 1)))
        one, two = s.scalars(select(Speaker).order_by(Speaker.id)).all()
        one.merged_into_id = two.id  # a row pointing forward in its own table
    target = f"sqlite:///{tmp_path / 'new.db'}"
    rows = copy_database(url, target)
    assert rows == counts(_engine(url)) and rows["clips"] == 3 and rows["clip_revisions"] > 0
    with session_scope(target) as s:
        assert s.scalar(select(Speaker).where(Speaker.merged_into_id.is_not(None))).merged_into_id == two.id
        assert s.scalar(select(Clip).where(Clip.seq == 1)).training_eligible
    with pytest.raises(CopyError, match="not empty"):
        copy_database(url, target)
    with pytest.raises(CopyError, match="in use"):
        copy_database(url, url)

    monkeypatch.delenv("EMOTION_CLIPS_NEW_DB", raising=False)
    monkeypatch.setattr("emotion_clips.db.copy.REPO_ROOT", tmp_path)
    with pytest.raises(CopyError, match="set EMOTION_CLIPS_NEW_DB"):
        target_from_env("EMOTION_CLIPS_NEW_DB")
    (tmp_path / ".env").write_text("X=1\nEMOTION_CLIPS_NEW_DB='postgresql://u:p@h/db'\n")  # as hosts give it
    assert target_from_env("EMOTION_CLIPS_NEW_DB") == "postgresql+psycopg://u:p@h/db"
