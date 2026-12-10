"""File-upload identities, speaker declarations and concurrent duplicate rejection."""

import io
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import Mock

from sqlalchemy import func, select

from emotion_clips.db import session_scope
from emotion_clips.db.ingest import record_build
from emotion_clips.db.models import Clip, Source, SourceVideo, Speaker
from emotion_clips.db.repo import acting_user, get_project, get_tenant
from emotion_clips.services import library
from helpers import make_wav
from test_ingest import ROWS, write_build
from test_moments import api  # noqa: F401

VIDEO = "abcdefghijk"


def upload(client, data, **fields):
    return client.post(
        "/api/v1/sources",
        files={"file": ("recording.wav", data, "audio/wav")},
        data={"permission": "true", "youtube_video_id": VIDEO, "evidence_ref": "synthetic-consent", **fields},
    )


def test_file_video_id_is_canonical_and_duplicate_stops_before_decoding(api, tmp_path, monkeypatch):  # noqa: F811
    wav = make_wav(tmp_path / "recording.wav").read_bytes()
    first = upload(api, wav, youtube_video_id=f"https://youtu.be/{VIDEO}?t=30")
    assert first.status_code == 201
    assert first.json()["source"]["youtube_video_id"] == VIDEO
    decoder = Mock(side_effect=AssertionError("duplicate must not decode"))
    monkeypatch.setattr(library, "normalized_sha256", decoder)
    second = upload(api, b"different encoding")
    assert second.status_code == 409 and "YouTube video" in second.json()["detail"]
    assert not api.sent
    decoder.assert_not_called()


def test_video_validation_and_evidence_are_required(api, tmp_path):  # noqa: F811
    wav = make_wav(tmp_path / "recording.wav").read_bytes()
    assert upload(api, wav, youtube_video_id="invalid").status_code == 422
    assert upload(api, wav, evidence_ref=" ").status_code == 422
    assert not api.sent


def test_new_speaker_is_saved_and_carried_to_unreviewed_clips(api, url, tmp_path):  # noqa: F811
    wav = make_wav(tmp_path / "recording.wav", seconds=20).read_bytes()
    response = upload(api, wav, speaker_names=["  Asha  "])
    assert response.status_code == 201, response.text
    src_id = response.json()["source"]["id"]
    speaker_id = response.json()["source"]["upload_speaker_id"]
    build = tmp_path / "build"
    write_build(build, "recording.wav", [ROWS[0]])
    with session_scope(url) as session:
        source = session.get_one(Source, src_id)
        speaker = session.get_one(Speaker, speaker_id)
        assert speaker.name == "Asha" and source.num_speakers == 1
        record_build(session, source, build, "recording.wav", None)
        clip = session.scalar(select(Clip))
        assert clip.speaker_id == speaker.id
        assert clip.speaker_status == "unreviewed"
        assert clip.uid.startswith(f"youtube-{VIDEO}-")
        assert session.scalar(select(func.count(SourceVideo.id))) == 1


def test_existing_speaker_and_other_project_validation(api, url, tmp_path):  # noqa: F811
    with session_scope(url) as session:
        tenant = get_tenant(session)
        own = get_project(session, "default", tenant.slug)
        other = get_project(session, "other", tenant.slug)
        speaker = Speaker(project_id=own.id, key="known", name="Known")
        foreign = Speaker(project_id=other.id, key="foreign", name="Other")
        session.add_all([speaker, foreign])
        session.flush()
        own_id, other_id = speaker.id, foreign.id
    wav = make_wav(tmp_path / "recording.wav").read_bytes()
    assert upload(api, wav, speaker_ids=str(other_id)).status_code == 422
    result = upload(api, wav, speaker_ids=str(own_id))
    assert result.status_code == 201
    assert result.json()["source"]["upload_speaker_id"] == own_id


def test_concurrent_file_uploads_create_one_source_and_one_conflict(url, tmp_path):
    wav = make_wav(tmp_path / "recording.wav").read_bytes()
    barrier = Barrier(2)

    def submit():
        barrier.wait(10)
        try:
            with session_scope(url) as session:
                tenant = get_tenant(session)
                library.save_upload(
                    session,
                    tenant,
                    acting_user(session, tenant),
                    "recording.wav",
                    io.BytesIO(wav),
                    permission=True,
                    evidence_ref="synthetic-consent",
                    youtube_video_id=VIDEO,
                    speaker_names=["Asha"],
                )
            return "created"
        except library.DuplicateUploadError:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sorted(executor.map(lambda _: submit(), range(2))) == ["conflict", "created"]
    with session_scope(url) as session:
        assert session.scalar(select(func.count(Source.id))) == 1
        assert session.scalar(select(func.count(Speaker.id))) == 1


def test_url_import_reuses_file_video_without_download(api, url, tmp_path, monkeypatch):  # noqa: F811
    wav = make_wav(tmp_path / "recording.wav").read_bytes()
    first = upload(api, wav)
    downloader = Mock(side_effect=AssertionError("must reuse local upload"))
    monkeypatch.setattr(library, "download_youtube", downloader)
    with session_scope(url) as session:
        tenant = get_tenant(session)
        source, created = library.import_youtube(
            session, tenant, acting_user(session, tenant), VIDEO, True, "synthetic-consent"
        )
        assert source.id == first.json()["source"]["id"] and not created
    downloader.assert_not_called()


def test_multiple_participants_do_not_assign_one_voice_to_every_clip(api, url, tmp_path):  # noqa: F811
    wav = make_wav(tmp_path / "recording.wav", seconds=20).read_bytes()
    response = upload(api, wav, speaker_names=["Asha", "Ravi", "asha"])
    assert response.status_code == 201, response.text
    result = response.json()["source"]
    assert len(result["upload_speaker_ids"]) == 2 and result["upload_speaker_id"] is None
    build = tmp_path / "build"
    write_build(build, "recording.wav", [ROWS[0]])
    with session_scope(url) as session:
        source = session.get_one(Source, result["id"])
        assert source.num_speakers == 2
        record_build(session, source, build, "recording.wav", None)
        clip = session.scalar(select(Clip))
        assert clip.speaker.key == ROWS[0]["speaker"]
        assert clip.speaker_status == "unreviewed"


def test_a_youtube_download_holds_up_nothing_else(url, tmp_path, monkeypatch):
    """While a video downloads, other work on the project (here: claiming the project, as an
    upload or a build does) goes ahead; only the same video waits."""
    import pytest
    from sqlalchemy import text

    from emotion_clips.db.repo import lock_project

    if not url.startswith("postgresql"):
        pytest.skip("SQLite has one writer at a time: there the download does hold the project")
    wav = make_wav(tmp_path / "recording.wav")
    others: list[str] = []

    def download(video_id, folder):
        with session_scope(url) as other:
            other.execute(text("SET LOCAL lock_timeout = '3s'"))
            lock_project(other, get_project(other, "default").id)  # times out if still held
            others.append("went ahead")
        out = folder / f"{video_id}.wav"
        out.write_bytes(wav.read_bytes())
        return out

    monkeypatch.setattr(library, "download_youtube", download)
    with session_scope(url) as session:
        tenant = get_tenant(session)
        source, created = library.import_youtube(
            session, tenant, acting_user(session, tenant), VIDEO, True, "synthetic-consent"
        )
        assert created and source.youtube_video_id == VIDEO
    assert others == ["went ahead"]
