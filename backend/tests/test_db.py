"""Schema, migrations, tenants and dataset numbers."""

import pytest
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.exc import IntegrityError

from emotion_clips.db import Clip, DeliverySpan, Moment, Tenant, User, session_scope
from emotion_clips.db.repo import (
    TenantNotFoundError,
    acting_user,
    add_source,
    get_tenant,
    seed,
    sync_categories,
)
from helpers import clip_fields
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
        "delivery_spans",
        "clip_revisions",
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


def test_bad_values_are_rejected_by_the_database(url, tmp_path):
    with session_scope(url) as s:
        src, _ = add_source(s, _wav(tmp_path / "x.wav"))
        assert src.seq == 1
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
        s.add(Clip(source_id=sid, review_status="maybe", **clip_fields()))
    with pytest.raises(IntegrityError), session_scope(url) as s:
        c = Clip(source_id=sid, **clip_fields())
        c.spans = [DeliverySpan(label="happy", start_s=0, end_s=1)]
        s.add(c)
    with pytest.raises(IntegrityError), session_scope(url) as s:
        s.add(Clip(source_id=sid, **clip_fields(start_s=2.0, end_s=1.0)))


def test_sources_are_numbered_per_project(url, tmp_path):
    with session_scope(url) as s:
        a, _ = add_source(s, _wav(tmp_path / "a.wav", seed=1))
        b, _ = add_source(s, _wav(tmp_path / "b.wav", seed=2))
        c, _ = add_source(s, _wav(tmp_path / "c.wav", seed=3), project="other")
        assert (a.seq, b.seq, c.seq) == (1, 2, 1)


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
