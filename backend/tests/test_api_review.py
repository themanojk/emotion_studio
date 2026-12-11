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
    # approved, but only one listening check answered: still to review until the rest are
    todo = client.get("/api/v1/clips", params={"status": "to_review"}).json()["items"]
    assert "1-1" in [c["display_number"] for c in todo]
    checks = dict.fromkeys(
        ("complete_words", "single_speaker", "no_background_or_music", "no_audible_artifacts",
         "transcript_correct", "channel_mix_reviewed"),
        True,
    )  # fmt: skip
    r = client.put(f"{base}/quality", json={"revision": rec["review"]["revision"], **checks})
    assert r.status_code == 200
    todo = client.get("/api/v1/clips", params={"status": "to_review"}).json()["items"]
    assert "1-1" not in [c["display_number"] for c in todo]

    # approved with spans, text and speaker but no listening checks stays in it (until /approve)
    c2 = f"/api/v1/clips/{ids['1-2']}"
    d2 = client.get(c2).json()
    spans2 = [{"label": "neutral", "start_s": 0, "end_s": 1}]
    rev = client.put(f"{c2}/spans", json={"revision": 1, "spans": spans2}).json()["record"]["review"][
        "revision"
    ]
    rev = client.put(f"{c2}/transcript", json={"revision": rev, "verbatim": "x", "languages": ["hi"]}).json()
    rev = client.put(
        f"{c2}/speaker",
        json={"revision": rev["record"]["review"]["revision"], "speaker_id": d2["proposed_speaker"]["id"]},
    ).json()["record"]["review"]["revision"]
    client.put(f"{c2}/review", json={"revision": rev, "status": "approved"})
    todo = client.get("/api/v1/clips", params={"status": "to_review"}).json()["items"]
    assert "1-2" in [c["display_number"] for c in todo]

    # one approved with only the decision saved stays in it
    r = client.put(f"/api/v1/clips/{ids['1-3']}/review", json={"revision": 1, "status": "approved"})
    assert r.status_code == 200
    todo = client.get("/api/v1/clips", params={"status": "to_review"}).json()["items"]
    assert "1-2" in [c["display_number"] for c in todo]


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


ALL_PASS = {
    k: True
    for k in (
        "intelligible",
        "complete_words",
        "single_speaker",
        "own_laugh",
        "no_background_or_music",
        "no_audible_artifacts",
        "transcript_correct",
        "channel_mix_reviewed",
    )
}


def _approval(d, **over):
    return {
        "revision": d["record"]["review"]["revision"],
        "spans": [{"label": "speaker_laughing_words", "start_s": 1.0, "end_s": 3.0}],
        "verbatim": "हाँ ठीक है",
        "languages": ["hi"],
        "speaker_id": d["proposed_speaker"]["id"],
        "split": "train",
        "quality": ALL_PASS,
        **over,
    }


def test_approve_as_heard_rights_per_recording_and_second_listener(client, ids):
    base = f"/api/v1/clips/{ids['1-1']}"
    d = client.get(base).json()

    # one step: spans, text, speaker, checks, split and decision in one revision
    r = client.put(f"{base}/approve", json=_approval(d), headers=MK)
    assert r.status_code == 200
    rec = r.json()["record"]
    assert rec["review"]["status"] == "approved" and rec["review"]["reviewer"] == "rev-mk"
    assert rec["review"]["revision"] == 2 and rec["split"] == "train"
    assert rec["speaker"]["assignment_status"] == "confirmed"
    assert rec["transcript"]["verbatim_text"] == "हाँ ठीक है"
    assert [sp["label"] for sp in rec["delivery"]["reviewed_spans"]] == ["speaker_laughing_words"]
    assert r.json()["revisions"][0]["note"] == "review: approved as heard"
    problems = r.json()["eligibility_problems"]
    assert problems == ["rights not approved", "expressive span needs a second listener"]

    # rights once for the whole recording: every clip of it changes, each with its own revision
    body = {"revision": 2, "status": "approved", "evidence_ref": "perm-1"}
    r = client.put(f"{base}/recording-rights", json=body, headers=MK).json()
    assert r["clips_changed"] == 3 and r["clip"]["record"]["rights"]["status"] == "approved"
    other = client.get(f"/api/v1/clips/{ids['1-2']}").json()["record"]
    assert other["rights"]["evidence_ref"] == "perm-1" and other["review"]["revision"] == 2
    again = client.put(f"{base}/recording-rights", json={**body, "revision": 3}, headers=MK).json()
    assert again["clips_changed"] == 0  # already set: nothing to change

    # the approved clip waits in the second-listener queue until a different person confirms it
    queue = client.get("/api/v1/clips", params={"status": "second_listen"}).json()["items"]
    assert [c["display_number"] for c in queue] == ["1-1"]
    second = {"revision": 3, "status": "approved", "second": True, "split": "train"}
    same = client.put(f"{base}/review", json=second, headers=MK)
    assert same.status_code == 422 and "different person" in same.json()["detail"]
    d = client.put(f"{base}/review", json=second, headers=A1).json()
    assert d["eligibility_problems"] == [] and d["record"]["review"]["second_reviewer"] == "rev-a1"
    assert client.get("/api/v1/clips", params={"status": "second_listen"}).json()["total"] == 0


def test_approve_refuses_failed_checks_and_empty_spans(client, ids):
    base = f"/api/v1/clips/{ids['1-2']}"
    d = client.get(base).json()
    r = client.put(f"{base}/approve", json=_approval(d, quality={**ALL_PASS, "intelligible": False}))
    assert r.status_code == 422 and "reject" in r.json()["detail"]
    assert client.put(f"{base}/approve", json=_approval(d, spans=[])).status_code == 422
    r = client.put(f"{base}/approve", json=_approval(d), headers=VIEWER)
    assert r.status_code == 403
    assert client.get(base).json()["record"]["review"]["status"] == "draft"


def test_delivery_filters_match_spans_without_duplicates(client, ids):
    # Suggestions alone must not count as saved emotion labels.
    assert client.get("/api/v1/clips", params={"delivery": "expressive"}).json()["total"] == 0
    for number, labels in (
        ("1-1", ["speaker_smiling", "speaker_smiling", "speaker_laughing_words"]),
        ("1-2", ["neutral", "standalone_laughter"]),
    ):
        r = client.put(
            f"/api/v1/clips/{ids[number]}/spans",
            json={"revision": 1, "spans": [
                {"label": label, "start_s": i * 0.5, "end_s": (i + 1) * 0.5}
                for i, label in enumerate(labels)
            ]}, headers=MK,
        )
        assert r.status_code == 200, r.text
    for delivery, expected in (
        ("speaker_smiling", ["1-1"]),
        ("speaker_laughing_words", ["1-1"]),
        ("standalone_laughter", ["1-2"]),
        ("neutral", ["1-2"]),
        ("expressive", ["1-1", "1-2"]),
        ("unlabeled", ["1-3"]),
    ):
        page = client.get("/api/v1/clips", params={"delivery": delivery}).json()
        assert page["total"] == len(expected)
        assert [c["display_number"] for c in page["items"]] == expected
    page = client.get("/api/v1/clips", params={"delivery": "expressive", "limit": 1, "offset": 1}).json()
    assert page["total"] == 2 and page["items"][0]["display_number"] == "1-2"
    assert client.get("/api/v1/clips", params={"delivery": "expressive", "eligible": True}).json()["total"] == 0
    assert client.get("/api/v1/clips", params={"delivery": "expressive", "tenant": "demo"}).json()["total"] == 0
    assert client.get("/api/v1/clips", params={"delivery": "invented"}).status_code == 422


def test_local_audio_link_checks_existence_and_tenant(client, ids, url):
    cid = ids["1-1"]
    response = client.get(f"/api/v1/clips/{cid}/audio-link")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"url": f"/api/v1/clips/{cid}/audio?kind=wav"}
    assert client.get(f"/api/v1/clips/{cid}/audio-link?tenant=demo").status_code == 404
    with session_scope(url) as s:
        s.get(Clip, cid).wav_path = "missing-test-audio.wav"
    assert client.get(f"/api/v1/clips/{cid}/audio-link").status_code == 404
