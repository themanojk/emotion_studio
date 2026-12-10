"""Upload a recording (its scan is queued), and export the dataset as a downloadable ZIP."""

import io
import zipfile

from sqlalchemy import select

from emotion_clips.db import Clip, session_scope
from helpers import make_wav
from test_api_review import MK, VIEWER
from test_moments import api  # noqa: F401  (fixture)
from test_package import approve_fully, built


def test_upload_registers_once_without_queuing_a_scan(api, tmp_path, data_dir):  # noqa: F811
    wav = make_wav(tmp_path / "in.wav", seconds=3).read_bytes()
    r = api.post(
        "/api/v1/sources",
        files={"file": ("my talk.wav", wav, "audio/wav")},
        data={"permission": "true"},
        headers=MK,
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["created"] and body["source"]["file_name"] == "my talk.wav"
    assert body["scan"] is None and not api.sent
    assert next((data_dir / "sources").glob("*.wav")).read_bytes() == wav

    again = api.post(
        "/api/v1/sources", files={"file": ("renamed.wav", wav, "audio/wav")}, data={"permission": "true"}
    )
    assert again.status_code == 409
    assert "already been uploaded" in again.json()["detail"]
    assert not api.sent  # known audio: no second scan

    import hashlib

    known = api.post("/api/v1/sources/check", json={"sha256": hashlib.sha256(wav).hexdigest()}).json()
    assert known["source"]["id"] == body["source"]["id"]
    assert api.post("/api/v1/sources/check", json={"sha256": "0" * 64}).json() == {"source": None}
    assert api.post("/api/v1/sources/check", json={"sha256": "not-a-hash"}).status_code == 422
    # the upload was moved into the cache, not copied: no stray temporary folders are left
    assert [p.name for p in (data_dir / "sources").iterdir() if p.is_dir()] == []

    bad = api.post("/api/v1/sources", files={"file": ("notes.txt", b"hello", "text/plain")})
    assert bad.status_code == 422 and "not an audio file" in bad.json()["detail"]
    viewer = api.post("/api/v1/sources", files={"file": ("x.wav", wav, "audio/wav")}, headers=VIEWER)
    assert viewer.status_code == 403


def test_export_scopes_and_download(api, url, tmp_path):  # noqa: F811
    built(url, tmp_path)
    page = api.get("/api/v1/exports").json()
    assert page == {"exports": [], "counts": {"all": 3, "approved": 0, "eligible": 0}, "blocking": {}}
    r = api.post("/api/v1/exports", json={"scope": "eligible"})
    assert r.status_code == 422 and "training-eligible" in r.json()["detail"]

    r = api.put(f"/api/v1/clips/{1}/review", json={"revision": 1, "status": "approved"})
    blocking = api.get("/api/v1/exports").json()["blocking"]
    assert blocking["rights not approved"] == 1 and blocking["no reviewed delivery span"] == 1

    with session_scope(url) as s:
        approve_fully(s, s.scalar(select(Clip).where(Clip.seq == 1)))
    r = api.post("/api/v1/exports", json={}, headers=MK)  # eligible by default
    assert r.status_code == 201, r.text
    exp = r.json()
    assert exp["clip_count"] == 1 and exp["scope"] == "eligible"
    assert exp["schema_version"] == "aayam-expressive-1.0"

    z = api.get(f"/api/v1/exports/{exp['id']}/download")
    assert z.status_code == 200 and z.headers["content-type"] == "application/zip"
    names = zipfile.ZipFile(io.BytesIO(z.content)).namelist()
    for want in ("manifest.jsonl", "field-contract.json", "collection-rules.txt", "index.html"):
        assert want in names
    assert any(n.startswith("annotations/") for n in names) and any(n.endswith("-24k.wav") for n in names)
    assert [e["id"] for e in api.get("/api/v1/exports").json()["exports"]] == [exp["id"]]
    assert api.get("/api/v1/exports/999/download").status_code == 404
    assert exp["gcs_folder"] is None and exp["console_url"] is None

    # local storage: there is no bucket to put it in
    r = api.post(f"/api/v1/exports/{exp['id']}/bucket", headers=MK)
    assert r.status_code == 422 and "local" in r.json()["detail"]


def test_an_export_goes_in_the_bucket_unpacked(api, url, tmp_path, monkeypatch):  # noqa: F811
    from emotion_clips.core import media
    from emotion_clips.core.settings import get_settings

    built(url, tmp_path)
    with session_scope(url) as s:
        approve_fully(s, s.scalar(select(Clip).where(Clip.seq == 1)))
    exp = api.post("/api/v1/exports", json={}, headers=MK).json()
    sent: list[tuple[str, list[str]]] = []

    def fake_tree(folder, prefix):
        sent.append(
            (prefix, sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()))
        )
        return f"gs://bucket/root/{prefix}/{folder.name}/"

    monkeypatch.setattr(media, "store_tree", fake_tree)
    monkeypatch.setattr(get_settings(), "media_storage", "gcs")
    assert api.post(f"/api/v1/exports/{exp['id']}/bucket", headers=VIEWER).status_code == 403
    r = api.post(f"/api/v1/exports/{exp['id']}/bucket", headers=MK)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["gcs_folder"] == f"gs://bucket/root/tenants/1/exports/packages/{exp['name']}/"
    assert out["console_url"] == (
        f"https://console.cloud.google.com/storage/browser/bucket/root/tenants/1/exports/packages/{exp['name']}/"
    )
    files = sent[0][1]
    assert "manifest.jsonl" in files and any(f.startswith("annotations/") for f in files)
    assert api.get("/api/v1/exports").json()["exports"][0]["gcs_folder"] == out["gcs_folder"]


def test_rights_once_per_recording(api, url, tmp_path):  # noqa: F811
    # confirmed at upload: the recording carries it
    wav = make_wav(tmp_path / "in.wav", seconds=3).read_bytes()
    r = api.post(
        "/api/v1/sources",
        files={"file": ("ok.wav", wav, "audio/wav")},
        data={"permission": "true", "evidence_ref": "perm-42"},
        headers=MK,
    ).json()
    assert r["source"]["rights_status"] == "approved" and r["source"]["rights_evidence_ref"] == "perm-42"

    # one call sets them for a recording's clips, and clips built later take them over
    built(url, tmp_path)
    with session_scope(url) as s:
        src_id = s.scalar(select(Clip.source_id))
    res = api.put(
        f"/api/v1/sources/{src_id}/rights", json={"status": "approved", "evidence_ref": "p-1"}, headers=MK
    )
    assert res.status_code == 200 and res.json()["clips_changed"] == 3
    assert {
        c["record"]["rights"]["status"] for c in (api.get(f"/api/v1/clips/{i}").json() for i in (1, 2, 3))
    } == {"approved"}
    assert (
        api.put(f"/api/v1/sources/{src_id}/rights", json={"status": "approved"}, headers=VIEWER).status_code
        == 403
    )

    from emotion_clips.db.ingest import record_build
    from emotion_clips.db.models import Source
    from emotion_clips.db.repo import start_run
    from test_ingest import ROWS, write_build

    with session_scope(url) as s:
        src = s.get(Source, src_id)
        for c in s.scalars(select(Clip).where(Clip.source_id == src_id)):
            s.delete(c)
        s.flush()
        write_build(tmp_path / "again", "talk.wav")
        record_build(s, src, tmp_path / "again", "talk.wav", start_run(s, "build", src).id)
        rights = {
            (c.rights_status, c.rights_evidence_ref)
            for c in s.scalars(select(Clip).where(Clip.source_id == src_id))
        }
    assert rights == {("approved", "p-1")} and ROWS


def test_preview_plays_short_audio_without_scan_and_checks_tenant(api, tmp_path):  # noqa: F811
    wav = make_wav(tmp_path / "preview.wav", seconds=2).read_bytes()
    response = api.post("/api/v1/sources", files={"file": ("preview.wav", wav)}, data={"permission": "true"})
    source_id = response.json()["source"]["id"]
    preview = api.get(f"/api/v1/sources/{source_id}/preview")
    assert preview.status_code == 200 and preview.content.startswith(b"RIFF")
    assert api.get(f"/api/v1/sources/{source_id}/preview?tenant=demo").status_code == 404
    assert response.json()["scan"] is None and not api.sent


def test_metadata_falls_back_to_ffprobe_when_soundfile_cannot_read(tmp_path, monkeypatch):
    import soundfile

    from emotion_clips.db.repo import probe

    wav = make_wav(tmp_path / "metadata.wav", seconds=2)

    def unsupported(*args):
        raise RuntimeError("unsupported audio container")

    monkeypatch.setattr(soundfile, "info", unsupported)
    result = probe(wav)
    assert result["duration_s"] == 2 and result["sample_rate"] > 0
    assert result["channels"] >= 1


def test_edit_recording_speakers_preserves_clip_reviews_and_checks_access(api, url, tmp_path):  # noqa: F811
    from emotion_clips.db.models import Source

    built(url, tmp_path)
    with session_scope(url) as s:
        source = s.scalar(select(Source))
        source_id = source.id
        before = [
            (clip.id, clip.speaker_id, clip.speaker_status, clip.revision) for clip in s.scalars(select(Clip))
        ]
    existing = api.post("/api/v1/speakers", json={"name": "Ravi"}).json()["id"]
    response = api.put(
        f"/api/v1/sources/{source_id}/speakers", json={"speaker_ids": [existing], "speaker_names": ["Mira"]}
    )
    assert response.status_code == 200, response.text
    assert len(response.json()["upload_speaker_ids"]) == 2 and response.json()["num_speakers"] == 2
    foreign = api.post("/api/v1/speakers?tenant=demo", json={"name": "Other tenant"}).json()["id"]
    assert (
        api.put(f"/api/v1/sources/{source_id}/speakers", json={"speaker_ids": [foreign]}).status_code == 422
    )
    assert api.put(f"/api/v1/sources/{source_id}/speakers?tenant=demo", json={}).status_code == 404
    assert api.put(f"/api/v1/sources/{source_id}/speakers", json={}, headers=VIEWER).status_code == 403
    cleared = api.put(f"/api/v1/sources/{source_id}/speakers", json={})
    assert cleared.status_code == 200
    assert cleared.json()["upload_speaker_ids"] == [] and cleared.json()["num_speakers"] is None
    with session_scope(url) as s:
        assert [
            (clip.id, clip.speaker_id, clip.speaker_status, clip.revision) for clip in s.scalars(select(Clip))
        ] == before
    assert not api.sent


def test_dashboard_shows_progress_per_recording_speaker_and_reviewer(api, url, tmp_path):  # noqa: F811
    built(url, tmp_path)
    with session_scope(url) as s:
        approve_fully(s, s.scalar(select(Clip).where(Clip.seq == 1)))
    d = api.get("/api/v1/dashboard").json()
    (rec,) = d["recordings"]
    assert rec["clips"] == 3 and rec["approved"] == 1 and rec["eligible"] == 1
    assert sum(sp["clips"] for sp in d["speakers"]) <= 3
    assert any(r["approved"] == 1 for r in d["reviewers"])
    assert len(d["activity"]) == 14 and sum(x["people"] + x["machine"] for x in d["activity"]) >= 1
    assert d["spot_checks"] == {"waiting": 0, "confirmed": 0, "rejected": 0}
