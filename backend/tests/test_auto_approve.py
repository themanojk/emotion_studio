"""Automatic approval: an owner may let the machine approve built drafts. Every such approval is
made by the reviewer "auto", leaves clips people touched alone, and the export says nobody listened."""

import io
import zipfile

from sqlalchemy import select

from emotion_clips.dataset.auto import auto_approve_clips, guessed_spans
from emotion_clips.dataset.review import set_review
from emotion_clips.db import Clip, session_scope
from emotion_clips.db.models import Source, User
from test_api_review import A1, MK
from test_moments import api  # noqa: F401  (fixture)
from test_package import built


def _rights(url):
    with session_scope(url) as s:
        for c in s.scalars(select(Clip)):
            c.rights_status, c.rights_evidence_ref = "approved", "permission-0001"
            c.rights_scope = "TTS research and training"


def test_owner_turns_on_automatic_approval(api, url, tmp_path):  # noqa: F811
    built(url, tmp_path)
    _rights(url)
    with session_scope(url) as s:  # a clip a person already decided stays theirs
        mk = s.scalar(select(User).where(User.handle == "rev-mk"))
        set_review(s, s.scalar(select(Clip).where(Clip.seq == 3)), mk, "rejected", reasons=["no_laughter"])
    assert api.get("/api/v1/project-settings").json()["auto_approve"] is False
    assert api.put("/api/v1/project-settings", json={"auto_approve": True}, headers=A1).status_code == 403

    r = api.put(
        "/api/v1/project-settings",
        json={"auto_approve": True, "require_second_listener": False},
        headers=MK,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["auto_approve"] is True and body["require_second_listener"] is False
    assert body["clips_approved"] == 2

    with session_scope(url) as s:
        clips = {c.seq: c for c in s.scalars(select(Clip))}
        for seq in (1, 2):
            c = clips[seq]
            assert c.review_status == "approved" and c.reviewer.handle == "auto"
            assert c.speaker_reviewer.handle == "auto" and all(sp.reviewer.handle == "auto" for sp in c.spans)
            assert c.training_eligible, seq
            assert c.verbatim_text == c.draft_text.strip()
        assert clips[3].review_status == "rejected" and clips[3].reviewer.handle == "rev-mk"
        robot = s.scalar(select(User).where(User.handle == "auto"))
        assert robot.is_active is False  # not a person, never in the reviewer lists

    ex = api.post("/api/v1/exports", json={"scope": "eligible"}, headers=MK)
    assert ex.status_code == 201, ex.text
    z = zipfile.ZipFile(io.BytesIO(api.get(f"/api/v1/exports/{ex.json()['id']}/download").content))
    read = {n.rsplit("/", 1)[-1]: z.read(n).decode() for n in z.namelist() if n.endswith((".txt", ".html"))}
    assert 'review.reviewer is "auto"' in read["collection-rules.txt"]
    assert "Approved automatically — nobody listened." in read["index.html"]

    # turning it off approves nothing more and keeps what was approved
    r = api.put("/api/v1/project-settings", json={"auto_approve": False}, headers=MK)
    assert r.json()["auto_approve"] is False and r.json()["clips_approved"] == 0


def test_a_build_in_an_auto_project_is_approved(url, tmp_path):
    built(url, tmp_path)
    with session_scope(url) as s:
        clips = list(s.scalars(select(Clip)))
        c = clips[0]
        c.speaker_id = None  # nothing to approve with: left for a person, with the reason
        approved, left = auto_approve_clips(s, clips, s.scalar(select(Source)).project.tenant_id)
        assert approved == len(clips) - 1 and left == {"no speaker was found": 1}
        assert c.review_status == "draft"
        again, _ = auto_approve_clips(s, clips, s.scalar(select(Source)).project.tenant_id)
        assert again == 0  # never twice


def test_guessed_spans_follow_the_review_screen(url, tmp_path):
    built(url, tmp_path)
    with session_scope(url) as s:
        c = s.scalar(select(Clip).where(Clip.seq == 1))
        c.machine_suggestions = [
            {"start_seconds": 2.0, "end_seconds": 3.0},
            {"start_seconds": 2.5, "end_seconds": 3.5},  # overlaps the first: dropped
        ]
        c.words = []
        assert [(x.label, x.start_s, x.end_s) for x in guessed_spans(c)] == [
            ("standalone_laughter", 2.0, 3.0)
        ]
        c.words = [{"start_seconds": 2.2, "end_seconds": 2.6, "text": "हाँ"}]
        assert guessed_spans(c)[0].label == "speaker_laughing_words"
        c.machine_suggestions = []
        assert [(x.label, x.start_s) for x in guessed_spans(c)] == [("neutral", 0.0)]
