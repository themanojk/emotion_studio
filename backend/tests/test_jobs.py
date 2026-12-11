"""Jobs don't get lost or stuck: recovery re-sends lost messages and picks up orphaned splits;
people can cancel and retry; a cancelled job stops at its next step."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from emotion_clips.api.moments import get_enqueue
from emotion_clips.db import Moment, Run, session_scope
from emotion_clips.services import jobs
from emotion_clips.services import moments as svc
from test_api_review import MK, VIEWER
from test_moments import api  # noqa: F401  (fixture)
from test_package import built


@pytest.fixture
def source(api, url, tmp_path):  # noqa: F811
    built(url, tmp_path)
    with session_scope(url) as s:
        src_id = s.scalar(select(Moment.source_id))
    api.put(f"/api/v1/sources/{src_id}/rights", json={"status": "approved", "evidence_ref": "synthetic-test"})
    # a queue that hands out message ids, like Redis does
    api.app.dependency_overrides[get_enqueue] = lambda: (
        lambda kind, rid: api.sent.append((kind, rid)) or f"q:{rid}"
    )
    return src_id


def _age(url, run_id, minutes, beat=None, status=None):
    with session_scope(url) as s:
        r = s.get(Run, run_id)
        r.started_at = datetime.now(UTC) - timedelta(minutes=minutes)
        if status:
            r.status = status
        if beat is not None:
            r.progress = {
                "step": "diarizing",
                "pct": 40,
                "at": (datetime.now(UTC) - timedelta(minutes=beat)).isoformat(),
            }


def _recover(url, waiting=lambda m: False):
    sent = []
    with session_scope(url) as s:
        done = jobs.recover(s, lambda kind, rid: sent.append((kind, rid)) or f"q:{rid}", waiting)
    return done, sent


def test_a_lost_message_is_sent_again_then_given_up_on(api, url, source):  # noqa: F811
    run = api.post(f"/api/v1/sources/{source}/scan", headers=MK).json()["id"]
    with session_scope(url) as s:
        assert s.get(Run, run).params["message"] == f"q:{run}"
    assert _recover(url)[1] == []  # just queued: give the message time to arrive
    _age(url, run, 5)
    assert _recover(url, waiting=lambda m: m == f"q:{run}")[1] == []  # still waiting in the queue
    done, sent = _recover(url)  # gone from the queue (the worker set it aside)
    assert done["resent"] == 1 and sent == [("find", run)]
    assert _recover(url)[0]["resent"] == 1
    done, _ = _recover(url)
    assert done["failed"] == 1
    with session_scope(url) as s:
        r = s.get(Run, run)
        assert r.status == "failed" and "never started" in r.error and r.params["sends"] == 3


def test_a_split_whose_worker_stopped_carries_on_a_scan_is_interrupted(api, url, source):  # noqa: F811
    split = api.post(f"/api/v1/sources/{source}/split", headers=MK).json()["id"]
    _age(url, split, 30, beat=10, status="running")
    done, sent = _recover(url)
    assert done["resumed"] == 1 and sent == [("split", split)]
    with session_scope(url) as s:
        r = s.get(Run, split)
        assert (r.status, r.params["resumes"]) == ("queued", 1)
    api.post(f"/api/v1/runs/{split}/cancel", headers=MK)
    scan = api.post(f"/api/v1/sources/{source}/scan", headers=MK).json()["id"]
    _age(url, scan, 30, beat=10, status="running")
    assert _recover(url)[0]["failed"] == 1
    _age(url, scan, 30, beat=1, status="running")  # a live job is left alone
    assert _recover(url)[0] == {"resent": 0, "resumed": 0, "failed": 0}


def test_cancel_and_retry(api, url, source, monkeypatch):  # noqa: F811
    run = api.post(f"/api/v1/sources/{source}/scan", headers=MK).json()["id"]
    assert api.post(f"/api/v1/runs/{run}/cancel", headers=VIEWER).status_code == 403
    assert (
        api.post(
            f"/api/v1/runs/{run}/cancel?tenant=demo", headers={"X-User-Handle": "demo-owner"}
        ).status_code
        == 404
    )
    assert api.post(f"/api/v1/runs/{run}/retry", headers=MK).status_code == 422  # not stopped yet
    r = api.post(f"/api/v1/runs/{run}/cancel", headers=MK).json()
    assert r["status"] == "failed" and r["error"].startswith("cancelled by")
    assert api.post(f"/api/v1/runs/{run}/cancel", headers=MK).status_code == 422

    # the worker got the message before the cancel: the job stops at its first step
    monkeypatch.setattr(svc, "_scores", lambda src, report: report("scoring", 1) or pytest.fail("ran"))
    svc.run_scan(run)  # no error: a cancelled job ends quietly
    with session_scope(url) as s:
        assert s.get(Run, run).error.startswith("cancelled by")

    again = api.post(f"/api/v1/runs/{run}/retry", headers=MK)
    assert again.status_code == 202 and again.json()["status"] == "queued" and again.json()["id"] != run
    assert api.sent[-1] == ("find", again.json()["id"])


def test_a_job_cancelled_while_running_stops_at_its_next_step(api, url, source, monkeypatch):  # noqa: F811
    run = api.post(f"/api/v1/sources/{source}/scan", headers=MK).json()["id"]
    steps = []

    def scoring(src, report):
        report("scoring", 10)
        steps.append("first")
        api.post(f"/api/v1/runs/{run}/cancel", headers=MK)  # someone presses Cancel meanwhile
        monkeypatch.setattr(svc.time, "monotonic", lambda: 1e12)  # the next report checks at once
        report("scoring", 50)
        steps.append("second")
        return {}

    monkeypatch.setattr(svc, "_scores", scoring)
    svc.run_scan(run)
    assert steps == ["first"]
    with session_scope(url) as s:
        assert s.get(Run, run).status == "failed"
