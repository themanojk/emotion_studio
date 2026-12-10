"""Schema, migrations and dataset numbers. Runs on SQLite; set EMOTION_CLIPS_TEST_PG to the URL
of an empty, throwaway Postgres database to run the same tests there (each test gets its own schema)."""
import os
import uuid
import wave

import numpy as np
import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from emotion_clips.db import Clip, Moment, Speaker, session_scope, upgrade
from emotion_clips.db.repo import add_source, dataset_summary, finish_run, start_run, sync_categories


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
    return u


def _wav(path, seconds=2.0, sr=16000, seed=0):
    y = (np.random.default_rng(seed).standard_normal(int(seconds * sr)) * 3000).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(y.tobytes())
    return path


def test_migration_creates_all_tables(url):
    names = set(inspect(create_engine(url)).get_table_names())
    assert {"projects", "sources", "speakers", "categories", "runs", "moments", "clips", "clip_moments",
            "exports", "alembic_version"} <= names


def test_categories_sync_from_yaml(url):
    with session_scope(url) as s:
        assert set(sync_categories(s)) >= {"laugh", "neutral"}
        assert sync_categories(s) == []          # second sync: nothing to change


def test_same_audio_is_registered_once(url, tmp_path):
    a = _wav(tmp_path / "a.wav")
    b = tmp_path / "renamed.wav"
    b.write_bytes(a.read_bytes())
    with session_scope(url) as s:
        src, created = add_source(s, a, num_speakers=1)
        assert created and src.duration_s == 2.0 and src.sample_rate == 16000
        again, created2 = add_source(s, b)
        assert not created2 and again.id == src.id and again.path.endswith("renamed.wav")


def test_summary_counts_kept_clips_per_emotion_and_speaker(url, tmp_path):
    with session_scope(url) as s:
        sync_categories(s)
        src, _ = add_source(s, _wav(tmp_path / "talk.wav", seconds=60))
        run = start_run(s, "build", src, {"threshold": 0.08})
        anita = Speaker(project_id=src.project_id, key="spk_001", name="Anita")
        s.add(anita)
        s.flush()
        m = Moment(source_id=src.id, category="laugh", start_ms=1000, end_ms=1600, score=0.3,
                   decision="accepted", run_id=run.id)
        s.add(m)
        for i, (emo, dur, status) in enumerate([("laugh", 6.0, "kept"), ("laugh", 9.0, "kept"),
                                                ("laugh", 5.0, "dropped"), ("neutral", 4.0, "kept")]):
            s.add(Clip(clip_key=f"talk_{i}", source_id=src.id, run_id=run.id, speaker_id=anita.id, emotion=emo,
                       start_s=i * 10, end_s=i * 10 + dur, duration_s=dur, audio_path=f"clips/{i}.wav",
                       status=status, moments=[m] if emo == "laugh" else []))
        finish_run(run)
    with session_scope(url) as s:
        d = dataset_summary(s)
        assert d["clips"] == 3 and d["clip_minutes"] == round(19 / 60, 2)
        assert d["by_emotion"]["laugh"]["clips"] == 2
        assert d["by_emotion"]["laugh"]["speakers"]["Anita"]["minutes"] == round(15 / 60, 2)
        assert d["moments"] == {"laugh": {"accepted": 1}}
        assert d["sources"] == 1 and d["source_minutes"] == 1.0
        assert dataset_summary(s, project="nope")["clips"] == 0


def test_bad_decision_and_unknown_emotion_rejected(url, tmp_path):
    with session_scope(url) as s:
        sync_categories(s)
        src, _ = add_source(s, _wav(tmp_path / "x.wav"))
        sid = src.id
    with pytest.raises(IntegrityError):
        with session_scope(url) as s:
            s.add(Moment(source_id=sid, category="laugh", start_ms=0, end_ms=10, score=0.1, decision="maybe"))
    with pytest.raises(IntegrityError):
        with session_scope(url) as s:
            s.add(Clip(clip_key="k", source_id=sid, emotion="joyful", start_s=0, end_s=1, duration_s=1,
                       audio_path="x.wav"))
