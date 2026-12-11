"""Many recordings at once: queue one job for each, see where each is in line, and read a job's
timestamped log after it ends."""

from emotion_clips.services import moments as svc
from test_api_review import MK, VIEWER
from test_jobs import source  # noqa: F401  (fixture)
from test_moments import api, scores  # noqa: F401  (fixture)


def test_process_many_and_read_the_log_afterwards(api, url, source, monkeypatch):  # noqa: F811
    # one recording queued; an unknown one says why it was not
    r = api.post("/api/v1/sources/process", json={"source_ids": [source, 9999], "job": "find"}, headers=MK)
    assert r.status_code == 202
    ok, missing = r.json()
    assert ok["run"]["status"] == "queued" and ok["error"] is None
    assert missing["run"] is None and "not found" in missing["error"]
    # asking again: already waiting, so not queued twice
    again = api.post("/api/v1/sources/process", json={"source_ids": [source], "job": "find"}, headers=MK)
    assert "already" in again.json()[0]["error"]
    assert (
        api.post(
            "/api/v1/sources/process", json={"source_ids": [source], "job": "find"}, headers=VIEWER
        ).status_code
        == 403
    )

    (item,) = api.get("/api/v1/runs", params={"source": source}).json()
    # the fixture's command-line build still counts as running on the same worker
    assert item["source_id"] == source and item["runs"][0]["ahead"] == 1

    def fake(src, report):
        report("reading the audio", 1)
        report("listening for laughter: 1 of 1 min", 50)
        return {"laugh": scores(), "music": scores(), "crowd": scores()}

    monkeypatch.setattr(svc, "_scores", fake)
    svc.run_scan(ok["run"]["id"])
    run = api.get("/api/v1/runs", params={"source": source}).json()[0]["runs"][0]
    assert run["status"] == "done" and run["ahead"] is None
    lines = [x["text"] for x in run["log"]]
    assert lines[0].startswith("Started")
    assert "Reading the audio" in lines and "Listening for laughter: 1 of 1 min" in lines
    assert lines[-1].startswith("Done in") and all(x["at"] for x in run["log"])


def test_queue_positions_follow_each_worker(url):
    from emotion_clips.db import Run, session_scope
    from emotion_clips.services.jobs import queue_positions

    with session_scope(url) as s:
        rows = [
            Run(kind="split", status="running"),
            Run(kind="find", status="queued"),
            Run(kind="split", status="queued"),
            Run(kind="build", status="queued"),
        ]
        s.add_all(rows)
        s.flush()
        ahead = queue_positions(s)
        assert [ahead.get(r.id) for r in rows] == [None, 0, 1, 1]
