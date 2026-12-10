"""Review API: queue, clip detail, audio, edits with revision checks, roles and tenant isolation."""

import pytest
from sqlalchemy import select

from emotion_clips.db import Clip, Speaker, session_scope
from emotion_clips.db.repo import add_source
from test_package import built

MK, A1, A2, VIEWER = ({"X-User-Handle": h} for h in ("rev-mk", "rev-a1", "rev-a2", "rev-v1"))


@pytest.fixture
def ids(url, tmp_path):
    built(url, tmp_path)
    with session_scope(url) as s:
        return {c.display_number: c.id for c in s.scalars(select(Clip))}


def test_users_for_the_picker(client):
    users = client.get("/api/v1/users").json()
    assert [u["handle"] for u in users] == ["rev-mk", "rev-a1", "rev-a2", "rev-v1"]
    assert users[3]["role"] == "viewer"


def test_queue_order_and_filters(client, ids):
    page = client.get("/api/v1/clips").json()
    assert page["total"] == 3
    assert [c["display_number"] for c in page["items"]] == ["1-1", "1-2", "1-3"]
    first = page["items"][0]
    assert first["source_file"] == "talk.wav" and (first["start_s"], first["end_s"]) == (10.2, 16.7)
    assert first["suggestions"] == 1 and first["reviewed_spans"] == 0
    assert first["review_status"] == "draft" and first["proposed_speaker"]["key"] == "spk_001"
    with_laugh = client.get("/api/v1/clips", params={"has_suggestion": True}).json()
    assert [c["display_number"] for c in with_laugh["items"]] == ["1-1", "1-2"]
    without = client.get("/api/v1/clips", params={"has_suggestion": False}).json()
    assert [c["display_number"] for c in without["items"]] == ["1-3"]
    assert client.get("/api/v1/clips", params={"status": "approved"}).json()["total"] == 0
    assert client.get("/api/v1/clips", params={"status": "to_review"}).json()["total"] == 3
    paged = client.get("/api/v1/clips", params={"limit": 1, "offset": 1}).json()
    assert paged["total"] == 3 and [c["display_number"] for c in paged["items"]] == ["1-2"]
    assert client.get("/api/v1/clips", params={"tenant": "demo"}).json()["total"] == 0


def test_detail(client, ids):
    d = client.get(f"/api/v1/clips/{ids['1-2']}").json()
    assert d["record"]["display_number"] == "1-2" and d["record"]["review"]["revision"] == 1
    assert d["record"]["delivery"]["machine_suggestions"][0]["label"] == "laughter_candidate"
    assert d["proposed_speaker"]["key"] == "spk_002"
    assert {sp["key"] for sp in d["speakers"]} == {"spk_001", "spk_002"}
    assert "review not approved" in d["eligibility_problems"]
    assert (d["prev_id"], d["next_id"]) == (ids["1-1"], ids["1-3"])
    filtered = client.get(f"/api/v1/clips/{ids['1-2']}", params={"has_suggestion": True}).json()
    assert (filtered["prev_id"], filtered["next_id"]) == (ids["1-1"], None)


def test_audio_serves_bytes_with_ranges_and_hides_other_tenants(client, ids, url, tmp_path):
    r = client.get(f"/api/v1/clips/{ids['1-1']}/audio")
    assert r.status_code == 200 and r.headers["content-type"] == "audio/wav" and r.content[:4] == b"RIFF"
    part = client.get(f"/api/v1/clips/{ids['1-1']}/audio", headers={"Range": "bytes=0-99"})
    assert part.status_code == 206 and len(part.content) == 100
    flac = client.get(f"/api/v1/clips/{ids['1-1']}/audio", params={"kind": "archive"})
    assert flac.status_code == 200 and flac.content[:4] == b"fLaC"
    assert client.get(f"/api/v1/clips/{ids['1-1']}/audio", params={"tenant": "demo"}).status_code == 404
    assert client.get(f"/api/v1/clips/{ids['1-1']}", params={"tenant": "demo"}).status_code == 404
    assert client.get("/api/v1/clips/99999").status_code == 404


def test_each_edit(client, ids, url):
    cid = ids["1-1"]
    base = f"/api/v1/clips/{cid}"
    spans = [
        {"label": "neutral", "start_s": 0, "end_s": 2.9},
        {"label": "speaker_laughing_words", "start_s": 2.9, "end_s": 4.0, "intensity": "moderate"},
    ]
    d = client.put(f"{base}/spans", json={"revision": 1, "spans": spans}, headers=MK).json()
    assert d["record"]["review"]["revision"] == 2
    assert [sp["reviewer"] for sp in d["record"]["delivery"]["reviewed_spans"]] == ["rev-mk", "rev-mk"]
    assert d["revisions"][0] == {
        **d["revisions"][0],
        "revision": 1,
        "note": "delivery spans",
        "changed_by": "rev-mk",
    }

    d = client.put(
        f"{base}/transcript", json={"revision": 2, "verbatim": "हाँ ठीक है", "languages": ["hi"]}
    ).json()
    assert d["record"]["transcript"]["verbatim_text"] == "हाँ ठीक है" and d["record"]["language"][
        "verified"
    ] == ["hi"]

    speaker_id = d["proposed_speaker"]["id"]
    d = client.put(f"{base}/speaker", json={"revision": 3, "speaker_id": speaker_id}, headers=A1).json()
    assert d["record"]["speaker"] == {
        "speaker_id": "spk_001",
        "assignment_status": "confirmed",
        "reviewer": "rev-a1",
    }

    d = client.put(f"{base}/quality", json={"revision": 4, "intelligible": True, "own_laugh": False}).json()
    q = d["record"]["quality"]
    assert q["intelligible"] is True and q["own_laugh"] is False and q["complete_words"] is None
    d = client.put(f"{base}/quality", json={"revision": 5, "own_laugh": None}).json()
    assert d["record"]["quality"]["own_laugh"] is None and d["record"]["quality"]["intelligible"] is True

    body = {"revision": 6, "status": "approved", "evidence_ref": "perm-1", "expiry": "2027-12-31"}
    d = client.put(f"{base}/rights", json=body).json()
    assert d["record"]["rights"]["status"] == "approved" and d["record"]["rights"]["expiry"] == "2027-12-31"

    d = client.put(f"{base}/review", json={"revision": 7, "status": "rejected", "reasons": ["  "]})
    assert d.status_code == 422 and "reason" in d.json()["detail"]
    d = client.put(f"{base}/review", json={"revision": 7, "status": "approved", "split": "train"}, headers=MK)
    rec = d.json()["record"]
    assert (
        rec["review"]["status"] == "approved"
        and rec["split"] == "train"
        and rec["review"]["reviewer"] == "rev-mk"
    )
    # an approved clip leaves the "to review" queue
    todo = client.get("/api/v1/clips", params={"status": "to_review"}).json()["items"]
    assert "1-1" not in [c["display_number"] for c in todo]


def test_stale_revision_is_409(client, ids):
    base = f"/api/v1/clips/{ids['1-1']}"
    assert client.put(f"{base}/quality", json={"revision": 1, "intelligible": True}).status_code == 200
    r = client.put(f"{base}/quality", json={"revision": 1, "intelligible": False})
    assert r.status_code == 409 and "revision 2" in r.json()["detail"]


def test_overlapping_spans_are_422(client, ids):
    spans = [
        {"label": "neutral", "start_s": 0, "end_s": 2},
        {"label": "speaker_smiling", "start_s": 1.5, "end_s": 3},
    ]
    r = client.put(f"/api/v1/clips/{ids['1-1']}/spans", json={"revision": 1, "spans": spans})
    assert r.status_code == 422 and "overlap" in r.json()["detail"]
    bad = client.put(
        f"/api/v1/clips/{ids['1-1']}/spans",
        json={"revision": 1, "spans": [{"label": "happy", "start_s": 0, "end_s": 1}]},
    )
    assert bad.status_code == 422


def test_viewer_and_unknown_users_cannot_write(client, ids):
    base = f"/api/v1/clips/{ids['1-1']}"
    r = client.put(f"{base}/quality", json={"revision": 1, "intelligible": True}, headers=VIEWER)
    assert r.status_code == 403 and "viewer" in r.json()["detail"]
    r = client.put(
        f"{base}/quality", json={"revision": 1, "intelligible": True}, headers={"X-User-Handle": "ghost"}
    )
    assert r.status_code == 403
    assert client.get(base, headers=VIEWER).status_code == 200  # reading is fine


def test_speaker_must_belong_to_the_project(client, ids, url, tmp_path):
    with session_scope(url) as s:
        src, _ = add_source(s, tmp_path / "talk.wav", project="other")
        s.add(Speaker(project_id=src.project_id, key="spk_x"))
        s.flush()
        other = s.scalar(select(Speaker.id).where(Speaker.key == "spk_x"))
    r = client.put(f"/api/v1/clips/{ids['1-1']}/speaker", json={"revision": 1, "speaker_id": other})
    assert r.status_code == 422 and "not a speaker of this project" in r.json()["detail"]
