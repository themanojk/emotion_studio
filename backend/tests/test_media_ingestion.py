"""No real videos: synthesized audio, a private-storage double, and independent DB transactions."""

import io
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, Event
from unittest.mock import Mock

import numpy as np
import pytest
import soundfile as sf
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from emotion_clips.core.errors import UserError
from emotion_clips.core.settings import get_settings
from emotion_clips.db import session_scope
from emotion_clips.db.models import Clip, Source, SourceVideo
from emotion_clips.db.repo import acting_user, get_tenant
from emotion_clips.pipeline.identity import normalized_sha256, youtube_clip_id, youtube_id
from emotion_clips.services import library
from helpers import make_wav
from test_moments import api  # noqa: F401

VIDEO = "dQw4w9WgXcQ"
OTHER = "abcdefghijk"


@pytest.mark.parametrize(
    "url",
    [
        VIDEO,
        f"https://www.youtube.com/watch?v={VIDEO}&list=abc&t=30",
        f"https://youtu.be/{VIDEO}?si=abc",
        f"https://m.youtube.com/watch?v={VIDEO}",
        f"https://www.youtube.com/shorts/{VIDEO}",
        f"https://youtube.com/live/{VIDEO}",
        f"https://www.youtube-nocookie.com/embed/{VIDEO}",
        f"https://youtube.com/embed/{VIDEO}",
    ],
)
def test_canonical_youtube_identity(url):
    assert youtube_id(url) == VIDEO


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example/watch?v=" + VIDEO,
        "https://youtube.com.evil.example/watch?v=" + VIDEO,
        "https://youtube.com@evil.example/watch?v=" + VIDEO,
        "https://youtube.com/playlist?list=x",
        "https://youtu.be/short",
        f"https://youtube.com/watch?v={VIDEO}&v={OTHER}",
        f"https://youtube.com:443/watch?v={VIDEO}",
        f"file://youtube.com/watch?v={VIDEO}",
        f"https://youtu.be/{VIDEO}/extra",
        "https://youtube.com:bad/watch?v=" + VIDEO,
    ],
)
def test_reject_non_video_and_unsafe_urls(url):
    with pytest.raises(UserError):
        youtube_id(url)


def test_decoded_hash_ignores_container_but_preserves_audio(tmp_path):
    wav = make_wav(tmp_path / "source.wav", seconds=1)
    data, rate = sf.read(wav, dtype="int16", always_2d=True)
    flac = tmp_path / "same.flac"
    sf.write(flac, data, rate, subtype="PCM_16")
    assert normalized_sha256(wav) == normalized_sha256(flac)
    changed = tmp_path / "different.wav"
    altered = data.copy()
    altered[0, 0] += 1
    sf.write(changed, altered, rate, subtype="PCM_16")
    assert normalized_sha256(changed) != normalized_sha256(wav)
    stereo = tmp_path / "stereo.wav"
    sf.write(stereo, np.repeat(data, 2, axis=1), rate, subtype="PCM_16")
    assert normalized_sha256(stereo) != normalized_sha256(wav)
    invalid = tmp_path / "bad.wav"
    invalid.write_bytes(b"invalid")
    with pytest.raises(UserError, match="normalize"):
        normalized_sha256(invalid)


def test_clip_ids_use_video_and_integer_milliseconds():
    assert youtube_clip_id(VIDEO, 12000, 18000) == f"youtube-{VIDEO}-12000-18000"
    assert youtube_clip_id(VIDEO, 12001, 18000) != youtube_clip_id(VIDEO, 12000, 18000)
    for start, end in [(-1, 100), (100, 100), (101, 100)]:
        with pytest.raises(ValueError):
            youtube_clip_id(VIDEO, start, end)


def fake_download(monkeypatch, wav):
    def copy(video, folder):
        dest = folder / "source.wav"
        dest.write_bytes(wav)
        return dest

    download = Mock(side_effect=copy)
    monkeypatch.setattr(library, "download_youtube", download)
    return download


def import_video(url, video=VIDEO, tenant_slug="littra"):
    with session_scope(url) as session:
        tenant = get_tenant(session, tenant_slug)
        source, created = library.import_youtube(
            session,
            tenant,
            acting_user(session, tenant),
            video,
            True,
            "synthetic-test-consent",
        )
        return source.id, created


def test_video_checked_before_download_and_alias_reuses_exact_audio(url, tmp_path, monkeypatch):
    download = fake_download(monkeypatch, make_wav(tmp_path / "source.wav").read_bytes())
    first = import_video(url)
    assert first[1]
    assert import_video(url, f"https://youtu.be/{VIDEO}?t=60") == (first[0], False)
    assert download.call_count == 1
    assert import_video(url, OTHER) == (first[0], False)
    assert download.call_count == 2
    assert import_video(url, OTHER) == (first[0], False)
    assert download.call_count == 2
    with session_scope(url) as session:
        assert session.scalar(select(func.count(Source.id))) == 1
        assert session.scalar(select(func.count(SourceVideo.id))) == 2
        source = session.get_one(Source, first[0])
        assert source.youtube_video_id == VIDEO and source.normalized_sha256
        assert source.rights_status == "approved"
    # Another tenant is not allowed to discover or inherit the first tenant's rights/source.
    second = import_video(url, tenant_slug="demo")
    assert second[1] and second[0] != first[0]


def test_authorization_blocks_download_and_upload(api, tmp_path, monkeypatch):  # noqa: F811
    download = fake_download(monkeypatch, b"unused")
    response = api.post(
        "/api/v1/sources/youtube",
        json={
            "url": VIDEO,
            "permission": False,
            "evidence_ref": "record",
        },
    )
    assert response.status_code == 422 and download.call_count == 0
    response = api.post(
        "/api/v1/sources/youtube",
        json={
            "url": VIDEO,
            "permission": True,
            "evidence_ref": "   ",
        },
    )
    assert response.status_code == 422 and download.call_count == 0
    wav = make_wav(tmp_path / "source.wav").read_bytes()
    response = api.post("/api/v1/sources", files={"file": ("source.wav", wav)})
    assert response.status_code == 422 and "permission" in response.json()["detail"]


def test_concurrent_same_video_downloads_once(url, tmp_path, monkeypatch):
    wav = make_wav(tmp_path / "source.wav").read_bytes()
    entered, release = Event(), Event()
    calls = []

    def download(video, folder):
        calls.append(video)
        entered.set()
        assert release.wait(10)
        dest = folder / "source.wav"
        dest.write_bytes(wav)
        return dest

    monkeypatch.setattr(library, "download_youtube", download)
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(import_video, url)
        assert entered.wait(10)
        second = executor.submit(import_video, url)
        release.set()
        one, two = first.result(15), second.result(15)
    assert one[0] == two[0] and sorted([one[1], two[1]]) == [False, True]
    assert calls == [VIDEO]


def test_concurrent_distinct_ids_same_audio_share_one_source(url, tmp_path, monkeypatch):
    fake_download(monkeypatch, make_wav(tmp_path / "source.wav").read_bytes())
    barrier = Barrier(2)

    def run(video):
        barrier.wait(10)
        return import_video(url, video)

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(run, video) for video in (VIDEO, OTHER)]
        rows = [future.result(15) for future in futures]
    assert len({row[0] for row in rows}) == 1
    assert sum(row[1] for row in rows) == 1


def test_failed_upload_rolls_back_claim_then_retry_succeeds(url, tmp_path, monkeypatch):
    download = fake_download(monkeypatch, make_wav(tmp_path / "source.wav").read_bytes())
    store = Mock(side_effect=RuntimeError("storage unavailable"))
    monkeypatch.setattr(library, "store_file", store)
    with pytest.raises(RuntimeError):
        import_video(url)
    with session_scope(url) as session:
        assert session.scalar(select(func.count(SourceVideo.id))) == 0
        assert session.scalar(select(func.count(Source.id))) == 0
    store.side_effect = lambda path, prefix, original_name=None: str(path)
    assert import_video(url)[1]
    assert download.call_count == 2


def test_database_uniqueness_cannot_be_bypassed(url, tmp_path, monkeypatch):
    fake_download(monkeypatch, make_wav(tmp_path / "source.wav").read_bytes())
    source_id, _ = import_video(url)
    with pytest.raises(IntegrityError), session_scope(url) as session:
        source = session.get_one(Source, source_id)
        session.add(
            SourceVideo(
                project_id=source.project_id, source_id=source.id, video_id=VIDEO, evidence_ref="again"
            )
        )
    for field in ("normalized_sha256", "youtube_video_id"):
        with pytest.raises(IntegrityError), session_scope(url) as session:
            source = session.get_one(Source, source_id)
            session.add(
                Source(
                    project_id=source.project_id,
                    seq=2,
                    sha256="f" * 64,
                    file_name="other.wav",
                    **{field: getattr(source, field)},
                )
            )


def test_upload_container_alias_reuses_assets_and_never_reapproves_rejected_source(url, tmp_path):
    wav = make_wav(tmp_path / "source.wav")
    data, rate = sf.read(wav, dtype="int16")
    flac = tmp_path / "source.flac"
    sf.write(flac, data, rate, subtype="PCM_16")
    with session_scope(url) as session:
        tenant = get_tenant(session)
        user = acting_user(session, tenant)
        first, created = library.save_upload(
            session, tenant, user, wav.name, io.BytesIO(wav.read_bytes()), permission=True
        )
        first.rights_status = "rejected"
        with pytest.raises(library.DuplicateUploadError):
            library.save_upload(
                session, tenant, user, flac.name, io.BytesIO(flac.read_bytes()), permission=True
            )
        assert created and first.rights_status == "rejected"


def test_upload_size_limit(url, monkeypatch):
    monkeypatch.setenv("EMOTION_CLIPS_UPLOAD_MAX_BYTES", "3")
    get_settings.cache_clear()
    with session_scope(url) as session, pytest.raises(UserError, match="size limit"):
        tenant = get_tenant(session)
        library.save_upload(
            session, tenant, acting_user(session, tenant), "x.wav", io.BytesIO(b"1234"), permission=True
        )


def test_youtube_clips_reuse_exact_intervals_without_reextracting(url, tmp_path, monkeypatch):
    from emotion_clips.db import ingest
    from test_ingest import ROWS, make_source, write_build

    folder = tmp_path / "build"
    write_build(folder, "talk.wav", [ROWS[0], ROWS[0]])
    with session_scope(url) as session:
        source = make_source(session, tmp_path)
        source.youtube_video_id = VIDEO
        source.rights_status = "approved"
        counts = ingest.record_build(session, source, folder, "talk.wav", None)
        assert counts["new"] == 1 and counts["duplicates"] == 1
        clip = session.scalar(select(Clip))
        assert clip.uid == youtube_clip_id(VIDEO, 10200, 16700)
        original = Path(get_settings().data / clip.wav_path).read_bytes()
        monkeypatch.setattr(ingest, "extract", Mock(side_effect=AssertionError("must reuse clip")))
        counts = ingest.record_build(session, source, folder, "talk.wav", None)
        assert counts["new"] == 0
        assert Path(get_settings().data / clip.wav_path).read_bytes() == original
        assert session.scalar(select(func.count(Clip.id))) == 1


def test_download_is_canonical_bounded_and_ignores_user_configuration(tmp_path, monkeypatch):
    from emotion_clips.pipeline import identity

    commands = []

    def run(command, **kwargs):
        commands.append((command, kwargs))
        (tmp_path / "source.webm").write_bytes(b"synthetic")

    monkeypatch.setattr(identity.subprocess, "run", run)
    assert identity.download_youtube(VIDEO, tmp_path).name == "source.webm"
    command, options = commands[0]
    assert command[-1] == f"https://www.youtube.com/watch?v={VIDEO}"
    assert "--ignore-config" in command and "--no-playlist" in command
    assert "--max-filesize" in command and options["timeout"] > 0
    assert "--cookies" not in command and options["check"]


def test_failed_or_missing_download_is_retryable(tmp_path, monkeypatch):
    from emotion_clips.pipeline import identity

    monkeypatch.setattr(
        identity.subprocess, "run", Mock(side_effect=identity.subprocess.TimeoutExpired("download", 1))
    )
    with pytest.raises(UserError, match="download failed"):
        identity.download_youtube(VIDEO, tmp_path)
    monkeypatch.setattr(identity.subprocess, "run", Mock())
    with pytest.raises(UserError, match="did not produce"):
        identity.download_youtube(VIDEO, tmp_path)


def test_attaching_youtube_to_legacy_source_preserves_existing_clip_identity(url, tmp_path, monkeypatch):
    from emotion_clips.db import ingest
    from test_ingest import ROWS, make_source, write_build

    folder = tmp_path / "build"
    write_build(folder, "talk.wav", ROWS[:1])
    with session_scope(url) as session:
        source = make_source(session, tmp_path)
        source.normalized_sha256 = normalized_sha256(Path(source.path))
        source.rights_status = "approved"
        ingest.record_build(session, source, folder, "talk.wav", None)
        original_uid = session.scalar(select(Clip.uid))
        audio = Path(source.path).read_bytes()
    fake_download(monkeypatch, audio)
    source_id, created = import_video(url)
    assert not created
    with session_scope(url) as session:
        source = session.get_one(Source, source_id)
        assert source.youtube_video_id == VIDEO
        ingest.record_build(session, source, folder, "talk.wav", None)
        assert session.scalar(select(func.count(Clip.id))) == 1
        assert session.scalar(select(Clip.uid)) == original_uid


def test_processing_blocks_revoked_or_expired_rights(api, url, tmp_path):  # noqa: F811
    from emotion_clips.db.repo import add_source

    with session_scope(url) as session:
        source, _ = add_source(session, make_wav(tmp_path / "source.wav"))
        source_id = source.id
    assert api.post(f"/api/v1/sources/{source_id}/scan").status_code == 422
    with session_scope(url) as session:
        source = session.get_one(Source, source_id)
        source.rights_status, source.rights_expiry = "approved", "2000-01-01"
    assert api.post(f"/api/v1/sources/{source_id}/scan").status_code == 422
    assert not api.sent


def test_upgrade_preserves_populated_legacy_sources(tmp_path):
    from alembic import command
    from sqlalchemy import create_engine, text

    from emotion_clips.db.session import alembic_config, upgrade

    db = f"sqlite:///{tmp_path / 'legacy.db'}"
    upgrade(db, "0005")
    with create_engine(db).begin() as connection:
        # Populate the historical schema without selecting columns from newer ORM models.
        connection.execute(
            text("""
            INSERT INTO tenants (id, slug, name, is_active, created_at)
            VALUES (1, 'legacy', 'Legacy', true, CURRENT_TIMESTAMP)
        """)
        )
        connection.execute(
            text("""
            INSERT INTO projects (id, tenant_id, name, created_at)
            VALUES (1, 1, 'default', CURRENT_TIMESTAMP)
        """)
        )
        connection.execute(
            text("""
            INSERT INTO sources (project_id, seq, sha256, file_name, licence_note, added_at)
            VALUES (1, 1, :hash, 'legacy.wav', 'approved recording', CURRENT_TIMESTAMP)
        """),
            {"hash": "a" * 64},
        )
    upgrade(db)
    with session_scope(db) as session:
        source = session.scalar(select(Source))
        assert source.file_name == "legacy.wav" and source.normalized_sha256 is None
        assert source.youtube_video_id is None
    command.downgrade(alembic_config(db), "0005")
    upgrade(db)
    with session_scope(db) as session:
        assert session.scalar(select(func.count(Source.id))) == 1


def test_concurrent_clip_registration_reuses_one_clip(url, tmp_path):
    from emotion_clips.db import ingest
    from test_ingest import ROWS, make_source, write_build

    folder = tmp_path / "build"
    write_build(folder, "talk.wav", ROWS[:1])
    with session_scope(url) as session:
        source = make_source(session, tmp_path)
        source.youtube_video_id = VIDEO
        source_id = source.id
    barrier = Barrier(2)

    def build():
        with session_scope(url) as session:
            source = session.get_one(Source, source_id)
            barrier.wait(10)
            return ingest.record_build(session, source, folder, "talk.wav", None)

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(build) for _ in range(2)]
        rows = [future.result(15) for future in futures]
    assert sum(row["new"] for row in rows) == 1
    assert sum(row["duplicates"] for row in rows) == 1
    with session_scope(url) as session:
        assert session.scalar(select(func.count(Clip.id))) == 1
