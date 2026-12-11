"""Authorization: what a role may do, and that one team never reaches another team's things.
There is no sign-in: the acting user is the X-User-Handle the app sends (see api/auth.py)."""

from pathlib import Path

import pytest
from sqlalchemy import select

from emotion_clips.api import auth
from emotion_clips.db import Clip, Moment, Run, Speaker, session_scope
from test_api_review import MK, VIEWER
from test_moments import api  # noqa: F401  (fixture)
from test_package import built


@pytest.fixture
def ids(api, url, tmp_path):  # noqa: F811
    built(url, tmp_path)
    with session_scope(url) as s:
        clip = s.scalar(select(Clip).where(Clip.seq == 1))
        return {
            "clip": clip.id,
            "revision": clip.revision,
            "source": clip.source_id,
            "moment": s.scalar(select(Moment.id)),
            "speaker": s.scalar(select(Speaker.id)),
            "run": s.scalar(select(Run.id)),
            "url": url,
        }


def writes(i):
    """Every route that changes something, with a body that would otherwise be accepted."""
    c, src, sp = i["clip"], i["source"], i["speaker"]
    return [
        ("put", f"/api/v1/clips/{c}/spans", {"revision": i["revision"], "spans": []}),
        ("put", f"/api/v1/clips/{c}/transcript", {"revision": i["revision"], "verbatim": "x"}),
        ("put", f"/api/v1/clips/{c}/speaker", {"revision": i["revision"], "speaker_id": sp}),
        ("put", f"/api/v1/clips/{c}/quality", {"revision": i["revision"], "checks": {}}),
        ("put", f"/api/v1/clips/{c}/rights", {"revision": i["revision"], "status": "approved"}),
        ("put", f"/api/v1/clips/{c}/review", {"revision": i["revision"], "status": "approved"}),
        (
            "put",
            f"/api/v1/clips/{c}/approve",
            {
                "revision": i["revision"],
                "spans": [{"label": "neutral", "start_s": 0, "end_s": 1}],
                "verbatim": "x",
                "languages": ["hi"],
                "speaker_id": sp,
                "split": "train",
                "quality": {},
            },
        ),
        ("put", f"/api/v1/clips/{c}/recording-rights", {"revision": i["revision"], "status": "approved"}),
        ("put", f"/api/v1/sources/{src}/rights", {"status": "approved"}),
        ("put", f"/api/v1/sources/{src}/speakers", {"speaker_ids": [], "speaker_names": []}),
        ("post", f"/api/v1/sources/{src}/scan", None),
        ("post", f"/api/v1/sources/{src}/build", None),
        ("post", f"/api/v1/sources/{src}/split", None),
        ("put", f"/api/v1/moments/{i['moment']}", {"decision": "accepted"}),
        ("post", "/api/v1/speakers", {"name": "Somebody New"}),
        ("patch", f"/api/v1/speakers/{sp}", {"name": "Renamed"}),
        ("post", f"/api/v1/speakers/{sp}/merge", {"into_id": sp}),
        ("post", "/api/v1/exports", {"scope": "all"}),
        ("put", "/api/v1/project-settings", {"auto_approve": True}),
        ("post", f"/api/v1/runs/{i['run']}/cancel", None),
        ("post", f"/api/v1/runs/{i['run']}/retry", None),
        ("post", "/api/v1/sources/youtube", {"url": "dQw4w9WgXcQ", "permission": True, "evidence_ref": "x"}),
    ]


def send(api, method, path, body, headers):  # noqa: F811
    return api.request(method, path, json=body, headers=headers)


def test_a_viewer_changes_nothing(api, ids):  # noqa: F811
    allowed = [(m, p) for m, p, b in writes(ids) if send(api, m, p, b, VIEWER).status_code not in (401, 403)]
    assert allowed == []


def test_an_unknown_or_removed_user_changes_nothing(api, ids):  # noqa: F811
    nobody = {"X-User-Handle": "rev-nobody"}
    let = [
        (m, p, r.status_code, r.text[:80])
        for m, p, b in writes(ids)
        if (r := send(api, m, p, b, nobody)).status_code != 403
    ]
    assert let == [], "\n".join(map(str, let))


def test_another_team_never_reaches_this_teams_things(api, ids):  # noqa: F811
    """Ids of team "littra", asked for from team "demo": not found, for reads and changes."""
    demo = {"X-User-Handle": "demo-owner"}
    c, src, m = ids["clip"], ids["source"], ids["moment"]
    with session_scope(ids["url"]) as s:  # a job of this team, from the app
        s.get(Run, ids["run"]).source_id = src
    reads = [
        f"/api/v1/clips/{c}",
        f"/api/v1/clips/{c}/audio?kind=wav",
        f"/api/v1/sources/{src}/moments",
        f"/api/v1/sources/{src}/preview",
        f"/api/v1/moments/{m}/audio",
    ]
    leaked = [
        p
        for p in reads
        if api.get(f"{p}{'&' if '?' in p else '?'}tenant=demo", headers=demo).status_code != 404
    ]
    changed = []
    for method, path, body in writes(ids):
        if path in (
            "/api/v1/speakers",
            "/api/v1/exports",
            "/api/v1/project-settings",
            "/api/v1/sources/youtube",
        ):
            continue  # no id: these act on the asking team's own project
        r = api.request(method, f"{path}?tenant=demo", json=body, headers=demo)
        if r.status_code not in (404, 422):
            changed.append((method, path, r.status_code))
    assert leaked == [], leaked
    assert changed == [], changed
    assert api.get("/api/v1/sources?tenant=demo").json() == []
    assert api.get("/api/v1/clips?tenant=demo").json()["items"] == []
    assert api.get("/api/v1/dashboard?tenant=demo").json()["recordings"] == []


def test_settings_are_for_owners_and_admins(api, ids):  # noqa: F811
    annotator = {"X-User-Handle": "rev-a1"}
    assert (
        api.put("/api/v1/project-settings", json={"auto_approve": True}, headers=annotator).status_code == 403
    )
    assert api.put("/api/v1/project-settings", json={"auto_approve": True}, headers=MK).status_code == 200


def test_every_route_takes_its_team_and_user_from_one_place():
    """A route that looked up the team or user itself could skip the rules in api/auth.py."""
    for f in Path(auth.__file__).parent.glob("*.py"):
        if f.name != "auth.py":
            text = f.read_text()
            assert "get_tenant(" not in text and "resolve_user(" not in text, f.name
