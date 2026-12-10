"""Upload a recording (its scan is queued), and export the dataset as a downloadable ZIP."""

import io
import zipfile

from sqlalchemy import select

from emotion_clips.db import Clip, session_scope
from helpers import make_wav
from test_api_review import MK, VIEWER
from test_moments import api  # noqa: F401  (fixture)
from test_package import approve_fully, built


def test_upload_registers_once_and_queues_a_scan(api, tmp_path, data_dir):  # noqa: F811
    wav = make_wav(tmp_path / "in.wav", seconds=3).read_bytes()
    r = api.post("/api/v1/sources", files={"file": ("my talk.wav", wav, "audio/wav")}, headers=MK)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["created"] and body["source"]["file_name"] == "my talk.wav"
    assert body["scan"]["status"] == "queued" and api.sent == [("find", body["scan"]["id"])]
    assert (data_dir / "sources" / "my talk.wav").read_bytes() == wav

    again = api.post("/api/v1/sources", files={"file": ("renamed.wav", wav, "audio/wav")}).json()
    assert not again["created"] and again["source"]["id"] == body["source"]["id"]
    assert again["scan"] is None and len(api.sent) == 1  # known audio: no second scan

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
