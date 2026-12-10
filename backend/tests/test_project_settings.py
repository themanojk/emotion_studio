"""A project may waive the second listener: approval alone then makes a clip training-ready, the
second-listener queue empties, and the exported rules say the check was waived."""

from sqlalchemy import select

from emotion_clips.dataset.review import set_review
from emotion_clips.db import Clip, session_scope
from emotion_clips.db.models import User
from test_api_review import A1, MK, VIEWER
from test_moments import api  # noqa: F401  (fixture)
from test_package import approve_fully, built


def _approve_one_listener(url):
    """Everything a first listener does, rights included; no second listener."""
    with session_scope(url) as s:
        c = s.scalar(select(Clip).where(Clip.seq == 1))
        approve_fully(s, c)  # approves with rev-a1 as second listener; undo that part
        c.second_reviewer_id = None
        mk = s.scalar(select(User).where(User.handle == "rev-mk"))
        set_review(s, c, mk, "approved", split="train")
        return c.id


def test_waive_second_listener(api, url, tmp_path):  # noqa: F811
    built(url, tmp_path)
    cid = _approve_one_listener(url)
    assert api.get("/api/v1/project-settings").json() == {
        "project": "default",
        "require_second_listener": True,
        "auto_approve": False,
        "spot_checks": {"waiting": 0, "confirmed": 0, "rejected": 0},
    }
    assert api.get(f"/api/v1/clips/{cid}").json()["eligibility_problems"] == [
        "expressive span needs a second listener"
    ]
    assert api.get("/api/v1/clips", params={"status": "second_listen"}).json()["total"] == 1

    # annotators and viewers may not change the rules
    for who in (A1, VIEWER):
        assert (
            api.put(
                "/api/v1/project-settings", json={"require_second_listener": False}, headers=who
            ).status_code
            == 403
        )

    r = api.put("/api/v1/project-settings", json={"require_second_listener": False}, headers=MK)
    assert r.status_code == 200 and r.json()["clips_changed"] == 1
    d = api.get(f"/api/v1/clips/{cid}").json()
    assert d["eligibility_problems"] == [] and d["record"]["review"]["training_eligible"] is True
    assert d["record"]["review"]["second_reviewer"] is None  # nobody pretends a second listen happened
    assert api.get("/api/v1/clips", params={"status": "second_listen"}).json()["total"] == 0
    assert api.get("/api/v1/exports").json()["counts"]["eligible"] == 1

    # the export is valid and its rules say the check was waived
    ex = api.post("/api/v1/exports", json={"scope": "eligible"}, headers=MK)
    assert ex.status_code == 201, ex.text
    import io
    import zipfile

    z = zipfile.ZipFile(io.BytesIO(api.get(f"/api/v1/exports/{ex.json()['id']}/download").content))
    rules = next(n for n in z.namelist() if n.endswith("collection-rules.txt"))
    assert "second listener for expressive examples was waived" in z.read(rules).decode()

    # and back on: the clip waits for a second listener again
    r = api.put("/api/v1/project-settings", json={"require_second_listener": True}, headers=MK)
    assert r.json()["clips_changed"] == 1
    assert api.get(f"/api/v1/clips/{cid}").json()["record"]["review"]["training_eligible"] is False
