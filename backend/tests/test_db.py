"""Schema, migrations, tenants and dataset numbers."""

import pytest
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.exc import IntegrityError

from emotion_clips.db import Clip, Moment, Speaker, Tenant, User, session_scope
from emotion_clips.db.repo import (
    TenantNotFoundError,
    acting_user,
    add_source,
    dataset_summary,
    finish_run,
    get_tenant,
    seed,
    start_run,
    sync_categories,
)
from helpers import make_wav as _wav


def test_migration_creates_all_tables(url):
    names = set(inspect(create_engine(url)).get_table_names())
    assert {
        "tenants",
        "users",
        "projects",
        "sources",
        "speakers",
        "categories",
        "runs",
        "moments",
        "clips",
        "clip_moments",
        "exports",
        "alembic_version",
    } <= names


def test_categories_sync_from_yaml(url):
    with session_scope(url) as s:
        assert (
            sync_categories(s) == []
        )  # the fixture already synced laugh + neutral          # second sync: nothing to change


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
        src, _ = add_source(s, _wav(tmp_path / "talk.wav", seconds=60))
        run = start_run(s, "build", src, {"threshold": 0.08})
        anita = Speaker(project_id=src.project_id, key="spk_001", name="Anita")
        s.add(anita)
        s.flush()
        m = Moment(
            source_id=src.id,
            category="laugh",
            anchor_ms=1000,
            start_ms=1000,
            end_ms=1600,
            score=0.3,
            decision="accepted",
            run_id=run.id,
        )
        s.add(m)
        for i, (emo, dur, status) in enumerate(
            [
                ("laugh", 6.0, "kept"),
                ("laugh", 9.0, "kept"),
                ("laugh", 5.0, "dropped"),
                ("neutral", 4.0, "kept"),
            ]
        ):
            s.add(
                Clip(
                    clip_key=f"talk_{i}",
                    source_id=src.id,
                    run_id=run.id,
                    speaker_id=anita.id,
                    emotion=emo,
                    start_s=i * 10,
                    end_s=i * 10 + dur,
                    duration_s=dur,
                    audio_path=f"clips/{i}.wav",
                    status=status,
                    moments=[m] if emo == "laugh" else [],
                )
            )
        finish_run(run)
    with session_scope(url) as s:
        d = dataset_summary(s)
        assert d["clips"] == 3 and d["clip_minutes"] == round(19 / 60, 2)
        assert d["by_emotion"]["laugh"]["clips"] == 2
        assert d["by_emotion"]["laugh"]["speakers"]["Anita"]["minutes"] == round(15 / 60, 2)
        assert d["moments"] == {"laugh": {"accepted": 1}}
        assert d["sources"] == 1 and d["source_minutes"] == 1.0
        assert dataset_summary(s, project="nope")["clips"] == 0
        assert dataset_summary(s, tenant="demo")["clips"] == 0  # other tenants never see this data


def test_bad_decision_and_unknown_emotion_rejected(url, tmp_path):
    with session_scope(url) as s:
        src, _ = add_source(s, _wav(tmp_path / "x.wav"))
        sid = src.id
    with pytest.raises(IntegrityError), session_scope(url) as s:
        s.add(
            Moment(
                source_id=sid,
                category="laugh",
                anchor_ms=0,
                start_ms=0,
                end_ms=10,
                score=0.1,
                decision="maybe",
            )
        )
    with pytest.raises(IntegrityError), session_scope(url) as s:
        s.add(
            Clip(
                clip_key="k",
                source_id=sid,
                emotion="joyful",
                start_s=0,
                end_s=1,
                duration_s=1,
                audio_path="x.wav",
            )
        )


def test_seed_is_idempotent_and_tenants_are_separate(url, tmp_path):
    with session_scope(url) as s:
        assert seed(s) == {"tenants": 0, "users": 0, "projects": 0}
        assert {t.slug for t in s.scalars(select(Tenant))} == {"littra", "demo"}
        littra = get_tenant(s, "littra")
        assert acting_user(s, littra).email == "mk@littra.local"
        assert len(s.scalars(select(User).where(User.tenant_id == littra.id)).all()) == 4
        with pytest.raises(TenantNotFoundError):
            get_tenant(s, "nobody")
        # the same recording can live in two tenants without clashing
        f = _wav(tmp_path / "shared.wav")
        a, _ = add_source(s, f, tenant="littra")
        b, created = add_source(s, f, tenant="demo")
        assert created and a.id != b.id


def test_bad_role_rejected(url):
    with pytest.raises(IntegrityError), session_scope(url) as s:
        s.add(User(tenant_id=1, email="x@y.z", name="X", role="superhero"))
