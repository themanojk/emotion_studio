"""Exercise GCS preconditions, credential modes, immutable cache integrity and tenant-safe redirects."""

import hashlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from google.api_core.exceptions import NotFound, PreconditionFailed
from google.auth.credentials import Signing
from google.auth.exceptions import DefaultCredentialsError

from emotion_clips.core import media
from emotion_clips.core.settings import get_settings
from emotion_clips.db import session_scope
from test_moments import api  # noqa: F401
from test_package import built


@pytest.fixture
def gcs(monkeypatch):
    monkeypatch.setenv("EMOTION_CLIPS_MEDIA_STORAGE", "gcs")
    get_settings.cache_clear()
    objects = {}
    blobs = {}
    client = Mock()
    client._credentials = Mock(spec=Signing)
    bucket = SimpleNamespace(client=client)

    def blob_for(key):
        if key in blobs:
            return blobs[key]
        blob = Mock()
        blob.bucket = bucket

        def reload(**kwargs):
            if key not in objects:
                raise NotFound("missing")
            blob.size = len(objects[key])
            blob.metadata = {"sha256": hashlib.sha256(objects[key]).hexdigest()}

        def upload(filename, **kwargs):
            assert kwargs["if_generation_match"] == 0
            assert blob.cache_control == "private, max-age=0, no-store"
            if key in objects:  # what GCS does with if_generation_match=0
                raise PreconditionFailed("exists")
            objects[key] = Path(filename).read_bytes()

        def download(filename, **kwargs):
            Path(filename).write_bytes(objects[key])

        blob.reload.side_effect = reload
        blob.upload_from_filename.side_effect = upload
        blob.download_to_filename.side_effect = download
        blob.generate_signed_url.return_value = "https://storage.example/signed"
        blobs[key] = blob
        return blob

    bucket.blob = blob_for
    client.bucket.return_value = bucket
    monkeypatch.setattr(media, "_client", lambda: client)
    return SimpleNamespace(objects=objects, blobs=blobs, client=client)


def test_upload_reuse_and_atomic_cache_integrity(gcs, tmp_path):
    path = tmp_path / "audio.wav"
    path.write_bytes(b"synthetic media")
    uri = media.store_file(path, "tenants/1/raw")
    assert uri.startswith("gs://voice-emotion/system_upload/tenants/1/raw/")
    assert media.store_file(path, "tenants/1/raw") == uri
    blob = next(iter(gcs.blobs.values()))
    assert blob.download_to_filename.call_count == 0  # the stored file is cached as it is sent
    cached = media.local_media(uri)
    assert cached.read_bytes() == path.read_bytes() and blob.download_to_filename.call_count == 0
    cached.unlink()  # as on another machine
    cached = media.local_media(uri)
    assert cached.read_bytes() == path.read_bytes()
    assert media.local_media(uri) == cached and blob.download_to_filename.call_count == 1
    cached.write_bytes(b"corrupt")
    assert media.local_media(uri).read_bytes() == path.read_bytes()
    assert blob.download_to_filename.call_count == 2
    assert not list(cached.parent.glob("*.part"))
    blob.make_public.assert_not_called()


def test_simultaneous_object_creation_is_verified(gcs, tmp_path):
    path = tmp_path / "audio.wav"
    path.write_bytes(b"audio")
    digest = media.digest_file(path)
    key = f"system_upload/raw/{digest}.wav"
    blob = gcs.client.bucket().blob(key)

    def race(filename, **kwargs):
        gcs.objects.setdefault(key, Path(filename).read_bytes())
        raise PreconditionFailed("another writer won")

    blob.upload_from_filename.side_effect = race
    assert media.store_file(path, "raw") == f"gs://voice-emotion/{key}"
    gcs.objects[key] = b"tampered object"
    with pytest.raises(media.MediaStorageError, match="does not match"):
        media.store_file(path, "raw")


def test_cache_rejects_corrupted_download_and_other_buckets(gcs, tmp_path):
    path = tmp_path / "audio.wav"
    path.write_bytes(b"audio")
    uri = media.store_file(path, "raw")
    key = next(iter(gcs.objects))
    gcs.objects[key] = b"wrong"
    media.local_media(uri).unlink()  # not cached here: it must come from the bucket
    with pytest.raises(media.MediaStorageError, match="SHA-256"):
        media.local_media(uri)
    with pytest.raises(media.MediaStorageError, match="outside"):
        media.signed_url("gs://another-bucket/audio.wav")
    with pytest.raises(media.MediaStorageError, match="content-addressed"):
        media.local_media("gs://voice-emotion/unsafe.wav")


def test_adc_signing_and_iam_signblob(gcs, monkeypatch, tmp_path):
    path = tmp_path / "audio.wav"
    path.write_bytes(b"audio")
    uri = media.store_file(path, "raw")
    assert media.signed_url(uri) == "https://storage.example/signed"
    blob = next(iter(gcs.blobs.values()))
    options = blob.generate_signed_url.call_args.kwargs
    assert options["version"] == "v4" and options["method"] == "GET"
    assert options["expiration"].total_seconds() == 900
    gcs.client._credentials = Mock()
    with pytest.raises(media.MediaStorageError, match="cannot sign"):
        media.signed_url(uri)
    monkeypatch.setenv("EMOTION_CLIPS_GCS_SIGNER_EMAIL", "signer@example.iam.gserviceaccount.com")
    get_settings.cache_clear()
    gcs.client._credentials.token = "test-token"
    media.signed_url(uri)
    gcs.client._credentials.refresh.assert_called_once()
    options = blob.generate_signed_url.call_args.kwargs
    assert options["access_token"] == "test-token" and options["service_account_email"].startswith("signer@")


def test_missing_adc_is_actionable(monkeypatch):
    from google.cloud import storage

    monkeypatch.setattr(storage, "Client", Mock(side_effect=DefaultCredentialsError("missing")))
    with pytest.raises(media.MediaStorageError, match="Credentials are missing"):
        media._client()


def test_clip_playback_is_signed_only_after_tenant_check(api, url, tmp_path, monkeypatch):  # noqa: F811
    from sqlalchemy import select

    from emotion_clips.db.models import Clip

    built(url, tmp_path)
    with session_scope(url) as session:
        clip = session.scalar(select(Clip))
        clip.wav_path = "gs://voice-emotion/private.wav"
        clip_id = clip.id
    signer = Mock(return_value="https://storage.example/private?signature=test")
    monkeypatch.setattr(media, "signed_url", signer)
    response = api.get(f"/api/v1/clips/{clip_id}/audio?tenant=demo", follow_redirects=False)
    assert response.status_code == 404 and signer.call_count == 0
    response = api.get(f"/api/v1/clips/{clip_id}/audio", follow_redirects=False)
    assert response.status_code == 307 and response.headers["cache-control"] == "no-store"
    assert response.headers["location"] == signer.return_value
    signer.assert_called_once_with("gs://voice-emotion/private.wav")
    signer.reset_mock()
    response = api.get(f"/api/v1/clips/{clip_id}/audio-link?tenant=demo")
    assert response.status_code == 404 and signer.call_count == 0
    response = api.get(f"/api/v1/clips/{clip_id}/audio-link")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"url": "https://storage.googleapis.com/voice-emotion/private.wav"}
    signer.assert_not_called()
    with session_scope(url) as session:
        session.get(Clip, clip_id).wav_path = "gs://voice-emotion/folder/clip name #1%.wav"
    response = api.get(f"/api/v1/clips/{clip_id}/audio-link")
    assert response.json() == {
        "url": "https://storage.googleapis.com/voice-emotion/folder/clip%20name%20%231%25.wav"
    }
    signer.assert_not_called()



def test_backfill_reuses_approved_assets_preserves_reviews_and_skips_other_tenant(url, tmp_path, monkeypatch):
    from sqlalchemy import select

    from emotion_clips.db.models import Clip, Source
    from emotion_clips.db.repo import get_tenant
    from emotion_clips.services import media_backfill

    built(url, tmp_path)
    uploads = Mock(
        side_effect=lambda path, prefix: f"gs://voice-emotion/{prefix}/{media.digest_file(path)}{path.suffix}"
    )
    monkeypatch.setattr(media_backfill, "store_file", uploads)
    monkeypatch.setenv("EMOTION_CLIPS_MEDIA_STORAGE", "gcs")
    get_settings.cache_clear()
    with session_scope(url) as session:
        tenant = get_tenant(session)
        source = session.scalar(select(Source))
        source_id = source.id
        assert media_backfill.backfill(session, tenant)["skipped_rights"] == [source_id]
        source.rights_status = "approved"
        assert media_backfill.backfill(session, tenant)["eligible"] == [source_id]
        uploads.assert_not_called()
        clips_before = [(c.id, c.uid, c.revision) for c in session.scalars(select(Clip))]
        report = media_backfill.backfill(session, tenant, apply=True)
        assert report["eligible"] == [source_id] and source.normalized_sha256
        assert source.path.startswith("gs://voice-emotion/")
        assert uploads.call_count == 7  # source plus WAV and archive for three clips
        assert [(c.id, c.uid, c.revision) for c in session.scalars(select(Clip))] == clips_before
        assert all(c.wav_path.startswith("gs://") for c in session.scalars(select(Clip)))
        assert media_backfill.backfill(session, get_tenant(session, "demo"))["eligible"] == []


def test_gcs_source_and_clip_creation_share_the_storage_adapter(url, tmp_path, monkeypatch, gcs):
    import io

    from sqlalchemy import select

    from emotion_clips.db import ingest
    from emotion_clips.db.models import Clip
    from emotion_clips.db.repo import acting_user, get_tenant
    from emotion_clips.services.library import save_upload
    from helpers import make_wav
    from test_ingest import ROWS, write_build

    wav = make_wav(tmp_path / "input.wav", seconds=20).read_bytes()
    with session_scope(url) as session:
        tenant = get_tenant(session)
        source, created = save_upload(
            session, tenant, acting_user(session, tenant), "input.wav", io.BytesIO(wav), permission=True
        )
        assert created and source.path.startswith("gs://voice-emotion/")
        source.youtube_video_id = "dQw4w9WgXcQ"
        folder = tmp_path / "build"
        write_build(folder, "input.wav", ROWS[:1])
        ingest.record_build(session, source, folder, "input.wav", None)
        clip = session.scalar(select(Clip))
        assert "/clips/dQw4w9WgXcQ/10200_16700/" in clip.wav_path
        assert clip.archive_path.startswith("gs://voice-emotion/")
        assert len(gcs.objects) == 3


def test_backfill_reports_missing_sources_and_requires_gcs(url, tmp_path):
    from emotion_clips.core.errors import UserError
    from emotion_clips.db.repo import add_source, get_tenant
    from emotion_clips.services.media_backfill import backfill
    from helpers import make_wav

    with session_scope(url) as session:
        tenant = get_tenant(session)
        source, _ = add_source(session, make_wav(tmp_path / "missing.wav"))
        source.path = None
        source.rights_status = "approved"
        assert backfill(session, tenant)["missing"] == [source.id]
        with pytest.raises(UserError, match="requires"):
            backfill(session, tenant, apply=True)


def test_backfill_reports_existing_duplicates_without_deleting(gcs, url, tmp_path):
    import soundfile as sf
    from sqlalchemy import func, select

    from emotion_clips.db.models import Source
    from emotion_clips.db.repo import add_source, get_tenant
    from emotion_clips.services.media_backfill import backfill
    from helpers import make_wav

    wav = make_wav(tmp_path / "original.wav", seconds=1)
    data, rate = sf.read(wav, dtype="int16")
    flac = tmp_path / "same.flac"
    sf.write(flac, data, rate, subtype="PCM_16")
    with session_scope(url) as session:
        first, _ = add_source(session, wav)
        second, _ = add_source(session, flac)
        first.rights_status = second.rights_status = "approved"
        result = backfill(session, get_tenant(session), apply=True)
        assert result["exact_duplicates"] == [second.id]
        assert first.normalized_sha256 and second.normalized_sha256 is None
        assert session.scalar(select(func.count(Source.id))) == 2
        assert wav.is_file() and flac.is_file()
        assert all(src.path.startswith("gs://") for src in (first, second))


def test_moment_snippets_are_persisted_reused_and_invalidated(gcs, url, tmp_path, monkeypatch):
    from sqlalchemy import select

    from emotion_clips.db.models import Moment
    from emotion_clips.services import moments

    built(url, tmp_path)
    decoder = Mock(side_effect=[b"first snippet", b"changed snippet"])
    monkeypatch.setattr(moments, "snippet_wav", decoder)
    with session_scope(url) as session:
        moment = session.scalar(select(Moment))
        moments.snippet_playback(session, moment)
        first_uri = moment.snippet_uri
        assert first_uri.startswith("gs://voice-emotion/")
        moments.snippet_playback(session, moment)
        assert decoder.call_count == 1
        moment.end_ms += 1000
        moments.snippet_playback(session, moment)
        assert decoder.call_count == 2 and moment.snippet_uri != first_uri


def test_original_filename_is_preserved_with_hash_and_cache_verification(gcs, tmp_path):
    path = tmp_path / "cache.wav"
    path.write_bytes(b"synthetic audio")
    uri = media.store_file(path, "raw", original_name="My recording.wav")
    assert uri.endswith(f"/My recording-{media.digest_file(path)}.wav")
    assert uri.startswith("gs://voice-emotion/system_upload/")
    assert media.local_media(uri).read_bytes() == path.read_bytes()
