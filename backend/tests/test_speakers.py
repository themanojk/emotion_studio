"""Speakers: counts per voice, naming, merging two ids of one voice; browsing clips by speaker."""

from sqlalchemy import select

from emotion_clips.db import Clip, session_scope
from emotion_clips.db.ingest import get_speaker
from emotion_clips.db.models import Speaker
from test_api_review import MK, VIEWER
from test_moments import api  # noqa: F401  (fixture)
from test_package import approve_fully, built


def _by_key(api):  # noqa: F811
    return {sp["key"]: sp for sp in api.get("/api/v1/speakers").json()}


def test_list_rename_and_merge(api, url, tmp_path):  # noqa: F811
    built(url, tmp_path)
    with session_scope(url) as s:
        approve_fully(s, s.scalar(select(Clip).where(Clip.seq == 1)))
    sp = _by_key(api)
    assert set(sp) == {"spk_001", "spk_002"}
    one, two = sp["spk_001"], sp["spk_002"]
    assert (one["clips"], one["approved"], one["eligible"], two["clips"], two["name"]) == (
        2,
        1,
        1,
        1,
        "Anita",
    )
    assert one["sample_clip_id"] is not None and one["recordings"] == ["talk.wav"]
    assert one["seconds"] > 0 and two["seconds"] == 0
    assert list(sp) == ["spk_001", "spk_002"]  # most reviewed audio first

    # browse a speaker's clips
    page = api.get("/api/v1/clips", params={"speaker_id": one["id"]}).json()
    assert page["total"] == 2 and all(c["proposed_speaker"]["key"] == "spk_001" for c in page["items"])
    assert api.get("/api/v1/clips", params={"eligible": True}).json()["total"] == 1

    # names: set, cleared, unique within the project, viewers may not
    r = api.patch(f"/api/v1/speakers/{one['id']}", json={"name": "  Ravi "}, headers=MK)
    assert r.status_code == 200 and r.json()["name"] == "Ravi"
    clash = api.patch(f"/api/v1/speakers/{one['id']}", json={"name": "anita"}, headers=MK)
    assert clash.status_code == 422 and "merge" in clash.json()["detail"]
    assert api.patch(f"/api/v1/speakers/{one['id']}", json={"name": "X"}, headers=VIEWER).status_code == 403
    assert api.patch("/api/v1/speakers/999", json={"name": "X"}, headers=MK).status_code == 404

    anitas = api.get("/api/v1/clips", params={"speaker_id": two["id"]}).json()["items"]
    assert len(anitas) == 1

    # merge: spk_002's clip moves to spk_001 (with a revision), spk_002 disappears
    bad = api.post(f"/api/v1/speakers/{one['id']}/merge", json={"into_id": one["id"]}, headers=MK)
    assert bad.status_code == 422
    r = api.post(f"/api/v1/speakers/{two['id']}/merge", json={"into_id": one["id"]}, headers=MK)
    assert r.status_code == 200 and r.json()["clips_moved"] == 1
    sp = _by_key(api)
    assert set(sp) == {"spk_001"} and sp["spk_001"]["clips"] == 3 and sp["spk_001"]["name"] == "Ravi"
    moved = api.get(f"/api/v1/clips/{anitas[0]['id']}").json()
    assert moved["revisions"][0]["note"] == "speaker spk_002 merged into spk_001"
    again = api.post(f"/api/v1/speakers/{two['id']}/merge", json={"into_id": one["id"]}, headers=MK)
    assert again.status_code == 422

    # a later build that still says spk_002 lands on spk_001
    with session_scope(url) as s:
        src = s.scalar(select(Clip)).source
        assert get_speaker(s, src.project_id, "spk_002", None).key == "spk_001"  # type: ignore[union-attr]
        assert s.scalar(select(Speaker).where(Speaker.key == "spk_002")).merged_into_id is not None  # type: ignore[union-attr]


def test_merging_keeps_a_name(api, url, tmp_path):  # noqa: F811
    built(url, tmp_path)
    sp = _by_key(api)
    r = api.post(
        f"/api/v1/speakers/{sp['spk_002']['id']}/merge", json={"into_id": sp["spk_001"]["id"]}, headers=MK
    )
    assert r.json()["into"]["name"] == "Anita"


def test_clip_text_search(api, url, tmp_path):  # noqa: F811
    built(url, tmp_path)
    items = api.get("/api/v1/clips").json()["items"]
    word = items[0]["draft_text"].split()[0]
    found = api.get("/api/v1/clips", params={"text": word}).json()["items"]
    assert items[0]["id"] in [c["id"] for c in found]
    assert api.get("/api/v1/clips", params={"text": "zzz-nowhere"}).json()["total"] == 0


def test_create_speaker_without_clips_and_reject_duplicate_names(api):  # noqa: F811
    created = api.post("/api/v1/speakers", json={"name": "  New voice  "}, headers=MK)
    assert created.status_code == 201, created.text
    speaker = created.json()
    assert speaker["name"] == "New voice"
    listing = api.get("/api/v1/speakers").json()
    assert listing[0]["id"] == speaker["id"] and listing[0]["clips"] == 0
    duplicate = api.post("/api/v1/speakers", json={"name": "new VOICE"}, headers=MK)
    assert duplicate.status_code == 422 and "already exists" in duplicate.json()["detail"]
    assert api.post("/api/v1/speakers", json={"name": " "}, headers=MK).status_code == 422
    assert api.post("/api/v1/speakers", json={"name": "Viewer voice"}, headers=VIEWER).status_code == 403
    other = api.post("/api/v1/speakers?tenant=demo", json={"name": "New voice"})
    assert other.status_code == 201 and other.json()["id"] != speaker["id"]
    assert len(api.get("/api/v1/speakers").json()) == 1
