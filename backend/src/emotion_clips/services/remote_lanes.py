"""Shared machines for the Library's remote jobs: one GPU machine and one CPU machine (a "lane"
each) that work through the recordings in turn, instead of a machine started, set up and removed
for every recording.

A lane is a RemoteMediaJob row of its own (state["lane"] true, state["stage"] gpu or cpu), driven
by the same coordinator pass as the recordings' jobs. Its machine installs the worker once, then
runs `run_lane`: it reads the lane's queue (queue.json in the bucket, written only by the
coordinator), runs each recording's stage as a separate process (`worker.remote stage ...`, exactly
what a machine of its own runs), and says what it is doing in lane.json. Each recording's progress,
result and error land in that recording's own folder, so its job reads them as before. A lane takes
new work while it has time left to finish it; with nothing to do for `remote_lane_idle_seconds` it
stops, and the coordinator removes the machine.

So a split of several recordings is a pipeline: the GPU machine analyses recording 2 while the CPU
machine makes recording 1's clip list. The machines never see the database or RunPod's key.
"""

from __future__ import annotations

import copy
import logging
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.remote_contract import JobSpec
from ..core.runpod import RunPod
from ..core.settings import get_settings
from ..db.models import Project, RemoteMediaJob, Tenant

logger = logging.getLogger(__name__)

QUEUE = "queue.json"  # the coordinator's: the recordings in order, and which were cancelled
STATUS = "lane.json"  # the machine's: what it runs, what it finished, when it last checked in
POLL_S = 5
SILENT_S = 180  # a machine that hasn't checked in for this long is gone
FIRST_CHECK_IN_S = 1800  # getting a machine and installing the worker take well under this
KILL_AFTER_S = 30  # a cancelled recording's process that ignores the polite stop
GONE = {"STOPPED", "EXITED", "FAILED", "TERMINATED"}


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(at: datetime | None = None) -> str:
    return (at or _now()).isoformat()


def _at(value: str) -> datetime | None:
    try:
        at = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=UTC)


def jobs_at_once(stage: str, analysis: bool = False) -> int:
    """Recordings a machine works on at once: one on the GPU (it has one card), a few on the CPU;
    one on a CPU machine that analyses too (an analysis takes all its cores)."""
    return get_settings().remote_lane_cpu_jobs if stage == "cpu" and not analysis else 1


def machine_kind(state: dict[str, Any], stage: str) -> tuple[str, bool]:
    """The shared machine a recording's stage runs on: (its kind, whether it analyses on CPU). A
    "Remote CPU" job (state machine="cpu") does both its stages on one CPU machine."""
    return ("cpu", True) if state.get("machine") == "cpu" else (stage, False)


# ---------------------------------------------------------------- on the machine


def run_lane(
    root: str,
    stage: str,
    jobs: int,
    idle_seconds: int,
    until: datetime,
    *,
    store: Any = None,
    start: Callable[[list[str]], Any] | None = None,
    clock: Callable[[], datetime] = _now,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Run the queue's recordings, `jobs` at a time, each in its own process, until there's been
    nothing to do for `idle_seconds` or too little time is left (before `until`) to finish one."""
    if store is None:
        from ..core.remote_storage import RemoteStorage

        store = RemoteStorage()
    timeout = get_settings().remote_stage_timeout_seconds

    def spawn(args: list[str]) -> Any:
        return subprocess.Popen([sys.executable, "-m", "emotion_clips.worker.remote", *args])

    start = start or spawn
    running: dict[int, Any] = {}
    stopping: dict[int, datetime] = {}
    status: dict[str, Any] = {"stage": stage, "started_at": _iso(clock()), "running": {}, "finished": {}}
    idle_since = clock()
    while True:
        now = clock()
        try:
            queue = store.read_json(f"{root}/{QUEUE}") or {}
        except Exception as exc:  # a bucket hiccup: keep going, read it again next time
            logger.warning("lane: queue unavailable (%s)", type(exc).__name__)
            queue = {"items": list(status.get("_items", []))}
        status["_items"] = queue.get("items", [])
        items = {int(i["seq"]): i for i in queue.get("items", [])}
        for seq, proc in list(running.items()):
            item = items.get(seq, {})
            code = proc.poll()
            if code is None:
                if item.get("cancelled"):
                    if seq not in stopping:
                        proc.terminate()
                        stopping[seq] = now
                    elif (now - stopping[seq]).total_seconds() > KILL_AFTER_S:
                        proc.kill()
                continue
            del running[seq]
            stopping.pop(seq, None)
            status["running"].pop(str(seq), None)
            status["finished"][str(seq)] = {"ended_at": _iso(now), "exit_code": code}
            logger.info("lane: item %s ended (exit %s)", seq, code)
            if code != 0 and not item.get("cancelled"):
                _record_exit(store, item, code)
        has_time = (until - now).total_seconds() > timeout
        for seq in sorted(items):
            item = items[seq]
            if seq in running or str(seq) in status["finished"]:
                continue
            if item.get("cancelled"):
                status["finished"][str(seq)] = {"ended_at": _iso(now), "cancelled": True}
                continue
            if len(running) >= jobs or not has_time:
                continue
            running[seq] = start(list(item["args"]))
            status["running"][str(seq)] = _iso(now)
            logger.info("lane: started item %s (job %s)", seq, item.get("job"))
        waiting = [
            seq
            for seq, item in items.items()
            if seq not in running and str(seq) not in status["finished"] and not item.get("cancelled")
        ]
        if running or (waiting and has_time):
            idle_since = now
        status["heartbeat_at"] = _iso(now)
        status["idle_since"] = None if idle_since == now else _iso(idle_since)
        finished = not running and (not has_time or (now - idle_since).total_seconds() >= idle_seconds)
        if finished:
            status["stopped_at"] = _iso(now)
        _publish(store, root, status)
        if finished:
            logger.info("lane: nothing more to do, stopping")
            return
        sleep(POLL_S)


def _publish(store: Any, root: str, status: dict[str, Any]) -> None:
    try:
        shown = {k: v for k, v in status.items() if not k.startswith("_")}
        store.put_json(f"{root}/{STATUS}", shown, mutable=True)
    except Exception as exc:  # the coordinator tolerates a missed check-in or two
        logger.warning("lane: status unavailable (%s)", type(exc).__name__)


def _record_exit(store: Any, item: dict[str, Any], code: int) -> None:
    """A recording's process died without saying why (killed for memory, say): its job fails
    with that, instead of waiting for its time limit."""
    root = item["root"]
    if store.read_json(f"{root}/done.json") or store.read_json(f"{root}/error.json"):
        return
    killed = code in (-9, 137)
    store.put_json(
        f"{root}/error.json",
        {
            "error_type": "OutOfMemory" if killed else "WorkerExited",
            "exit_code": code,
            "message": "The machine stopped this recording's process"
            + (" (killed: most likely out of memory)" if killed else f" (exit code {code})"),
        },
    )


# ---------------------------------------------------------------- the coordinator


def lane_root(lane: RemoteMediaJob) -> str:
    return str(lane.spec["output_uri"])


def accepting(lane: RemoteMediaJob) -> bool:
    """Whether a lane takes a new recording: not ending, not about to stop for being idle, and
    with time left on its machine to finish one."""
    settings = get_settings()
    if not lane.state.get("accepting", True) or lane.status not in ("queued", "launching", "running"):
        return False
    status = lane.progress or {}
    if status.get("stopped_at"):
        return False
    idle = _at(status["idle_since"]) if status.get("idle_since") else None
    margin = settings.remote_lane_idle_seconds - 4 * settings.remote_poll_seconds
    if idle and (_now() - idle).total_seconds() > margin:
        return False  # it may stop before it reads the queue again
    details = lane.state.get(lane.state.get("stage", "gpu"), {})
    stop_at = _at(details["stop_at"]) if details.get("stop_at") else None
    return not (stop_at and (stop_at - _now()).total_seconds() < settings.remote_stage_timeout_seconds + 300)


def open_lane(
    s: Session, tenant: Tenant, stage: str, member: RemoteMediaJob, analysis: bool = False
) -> RemoteMediaJob:
    """The team's machine for `stage` that takes new work, or a new one (started on the next pass).
    `analysis`: a CPU machine with the analysis's models too (a "Remote CPU" job's)."""
    from .remote_jobs import TERMINAL

    rows = s.scalars(
        select(RemoteMediaJob)
        .join(Project)
        .where(Project.tenant_id == tenant.id, RemoteMediaJob.status.not_in(TERMINAL))
        .order_by(RemoteMediaJob.created_at)
    )
    for lane in rows:
        if (
            lane.state.get("lane")
            and lane.state.get("stage") == stage
            and bool(lane.state.get("analysis")) == analysis
            and accepting(lane)
        ):
            return lane
    identity = uuid.uuid4().hex
    lane = RemoteMediaJob(
        id=identity,
        project_id=member.project_id,
        request_key=f"lane-{identity}",
        status="queued",
        spec={"output_uri": str(member.spec["output_uri"]).rsplit("/", 1)[0] + f"/lane-{identity}"},
        state={
            "lane": True,
            "stage": stage,
            stage: {"attempt": 1},
            "items": [],
            "accepting": True,
            **({"analysis": True} if analysis else {}),
        },
        progress={},
    )
    s.add(lane)
    s.flush()
    logger.info("Opening a shared %s machine (lane %s)", stage.upper(), identity)
    return lane


def _publish_queue(store: Any, lane: RemoteMediaJob, state: dict[str, Any]) -> None:
    items = state.get("items", [])
    mark = [len(items), sorted(i["seq"] for i in items if i.get("cancelled"))]
    if state.get("published") != mark:
        store.put_json(f"{lane_root(lane)}/{QUEUE}", {"items": items}, mutable=True)
        state["published"] = mark


def enqueue(
    store: Any,
    lane: RemoteMediaJob,
    job: RemoteMediaJob,
    args: list[str],
    root: str,
    stage: str | None = None,
) -> int:
    """Put a recording's stage at the end of a lane's queue; its number there."""
    state = copy.deepcopy(lane.state)
    stage = stage or str(job.state.get("stage") or "")
    finished = (lane.progress or {}).get("finished", {})
    for item in state["items"]:
        # already queued and not done (another coordinator overwrote the job's notes, say): one
        # entry per recording's stage, so the machine never does the same work twice
        if (
            item["job"] == job.id
            and item.get("stage", stage) == stage
            and not item.get("cancelled")
            and str(item["seq"]) not in finished
        ):
            return int(item["seq"])
    seq = len(state["items"]) + 1
    state["items"].append(
        {"seq": seq, "job": job.id, "stage": stage, "args": args, "root": root, "queued_at": _iso()}
    )
    _publish_queue(store, lane, state)
    lane.state = state
    return seq


def cancel_item(store: Any, lane: RemoteMediaJob, seq: int) -> None:
    """Take a recording out of a lane's queue, or stop it if the machine is working on it."""
    state = copy.deepcopy(lane.state)
    for item in state.get("items", []):
        if item["seq"] == seq and not item.get("cancelled"):
            item["cancelled"] = True
            _publish_queue(store, lane, state)
            lane.state = state
            return


def ahead_of(lane: RemoteMediaJob, seq: int) -> int:
    """Recordings before this one that the lane hasn't finished (the ones it's working on too)."""
    finished = (lane.progress or {}).get("finished", {})
    return sum(
        1
        for item in lane.state.get("items", [])
        if item["seq"] < seq and not item.get("cancelled") and str(item["seq"]) not in finished
    )


def lane_payload(lane: RemoteMediaJob, details: dict[str, Any]) -> dict[str, Any]:
    from .remote_jobs import machine_payload

    settings = get_settings()
    stage = str(lane.state["stage"])
    until = _now() + timedelta(seconds=settings.remote_lane_max_seconds - 120)
    command = ["python", "-m", "emotion_clips.worker.remote", "lane", "--root", lane_root(lane)]
    analysis = bool(lane.state.get("analysis"))
    command += ["--stage", stage, "--jobs", str(jobs_at_once(stage, analysis))]
    command += ["--idle", str(settings.remote_lane_idle_seconds), "--until", _iso(until)]
    return machine_payload(
        command,
        stage,
        details["name"],
        f"{lane_root(lane)}/bootstrap.json",
        settings.remote_lane_max_seconds,
        analysis=analysis,
    )


def reconcile_lane(
    s: Session, tenant: Tenant, lane: RemoteMediaJob, store: Any, provider: RunPod
) -> RemoteMediaJob:
    """One coordinator step for a shared machine: start it when it has work, watch it, and remove
    it once it stops (idle, out of time) or fails."""
    from .remote_jobs import _never_created, launch, now_iso

    lane.updated_at = _now()  # the Library shows a machine until half an hour after this
    state = copy.deepcopy(lane.state)
    stage = str(state["stage"])
    details = state.setdefault(stage, {"attempt": 1})
    details.setdefault("name", f"emotion-lane-{lane.id[:12]}-{stage}-{details['attempt']}")
    root = lane_root(lane)
    _publish_queue(store, lane, state)
    boot = store.read_json(f"{root}/bootstrap.json")
    status = store.read_json(f"{root}/{STATUS}")
    if boot:
        details["steps"] = boot.get("steps", [])
        if boot.get("failed"):
            state.setdefault("failure", f"Installing the software on the {stage.upper()} machine failed")
    if status:
        lane.progress = status
        details["worker_seen"] = True
    pod = provider.get(details["pod_id"]) if details.get("pod_id") else provider.find(details["name"])
    if pod:
        details["pod_id"] = pod["id"]
        details["provider_status"] = pod.get("status", "UNKNOWN")
        if pod.get("startedAt"):
            details["started_at"] = pod["startedAt"]
        details["stop_at"] = pod.get("stopAt", details.get("stop_at"))
        if stage == "cpu":
            details["allocated_cores"] = (pod.get("cpu") or {}).get(
                "vcpuCount", details.get("allocated_cores")
            )
    now = _now()
    attempted = details.get("attempted_at")
    stopped = bool(status and status.get("stopped_at"))
    machine = f"The shared {stage.upper()} machine"
    if attempted and not stopped and not state.get("ending"):
        heard = _at(status["heartbeat_at"]) if status and status.get("heartbeat_at") else None
        since = _at(attempted)
        if pod and pod.get("status") in GONE:
            state.setdefault("failure", f"{machine} stopped unexpectedly")
        elif details.get("pod_id") and not pod and lane.status in ("running", "launching"):
            state.setdefault("failure", f"{machine} disappeared")
        elif heard and (now - heard).total_seconds() > SILENT_S:
            state.setdefault("failure", f"{machine} stopped checking in")
        elif (
            not heard and since and (now - since).total_seconds() > FIRST_CHECK_IN_S and details.get("pod_id")
        ):
            state.setdefault("failure", f"{machine} never started working")
    waiting = any(not i.get("cancelled") for i in state.get("items", []))
    if not attempted and not waiting:
        state["ending"] = True  # everything it was opened for was cancelled: nothing to start
    if state.get("failure") or stopped or state.get("ending") or lane.status == "cancelling":
        state["accepting"], state["ending"] = False, True
        if pod:
            provider.terminate(pod["id"], details["name"])
            details.setdefault("termination_requested_at", now_iso())
            lane.status = "cleaning_up"
        elif attempted and not details.get("pod_id") and not _never_created(attempted):
            lane.error = "Creation outcome unresolved; inspect RunPod and reconcile the owned pod"
        else:
            details.setdefault("ended_at", now_iso())
            if state.get("failure"):
                lane.status, lane.error = "failed", state["failure"]
            else:
                lane.status = "cancelled" if lane.status == "cancelling" else "completed"
            logger.info("Shared %s machine (lane %s) %s", stage.upper(), lane.id, lane.status)
    elif pod:
        lane.status, lane.error = "running", None
    elif attempted:
        lane.status = "reconciling"
    else:
        return launch(
            s, tenant, lane, state, stage, lambda: lane_payload(lane, details), provider, serialize=False
        )
    lane.state = state
    return lane


def step_in_lane(
    s: Session,
    tenant: Tenant,
    job: RemoteMediaJob,
    state: dict[str, Any],
    stage: str,
    details: dict[str, Any],
    spec: JobSpec,
    root: str,
    store: Any,
) -> None:
    """One coordinator step for a recording that uses the shared machines: queue its stage on the
    lane, follow it there, and move on (or fail) once its own result (or error) is in the bucket."""
    from .remote_jobs import TERMINAL, now_iso, stage_args

    lane = s.get(RemoteMediaJob, details["lane"]) if details.get("lane") else None
    seq = int(details.get("seq") or 0)
    shown = (lane.progress or {}) if lane is not None else {}
    if not details.get("started_at"):
        began = shown.get("running", {}).get(str(seq))
        if details.get("worker_seen"):  # its own progress: the machine is working on it
            steps = details.get("worker_steps") or [{}]
            began = began or steps[0].get("started_at") or now_iso()
        if began:
            details["started_at"] = began
    if job.status == "cancelling":
        if lane is not None and seq:
            cancel_item(store, lane, seq)
        if lane is None or lane.status in TERMINAL or str(seq) not in shown.get("running", {}):
            details.setdefault("ended_at", now_iso())
            job.status = "cancelled"
        return
    machine = f"The shared {machine_kind(state, stage)[0].upper()} machine"
    began_at = _at(details["started_at"]) if details.get("started_at") else None
    if (
        began_at
        and not details.get("verified")
        and (_now() - began_at).total_seconds() > get_settings().remote_stage_timeout_seconds
    ):
        state.setdefault("failure", f"{stage.upper()} stage exceeded its time limit")
    if lane is not None and lane.status in TERMINAL and not details.get("verified"):
        if details.get("started_at") or str(seq) in shown.get("finished", {}):
            state.setdefault(
                "failure",
                f"{machine} stopped before finishing this recording"
                + (f" ({lane.error})" if lane.error else ""),
            )
        elif lane.status == "failed":
            state.setdefault("failure", f"{machine} failed: {lane.error or 'unknown error'}")
        else:
            lane = None  # it stopped before reaching this recording: queue it on another
    if details.get("verified") or state.get("failure"):
        if lane is not None and seq and not details.get("verified"):
            cancel_item(store, lane, seq)  # past its time limit, say: stop it on the machine
        details.setdefault("ended_at", now_iso())
        if state.get("failure"):
            job.status, job.error = "failed", state["failure"]
        elif stage == "gpu" and state.get("only") != "gpu":
            state["stage"], state["cpu"] = "cpu", {"attempt": 1}
            job.status, job.progress = "queued", {}
        else:
            job.status = "completed"
        return
    if lane is None:
        kind, analysis = machine_kind(state, stage)
        lane = open_lane(s, tenant, kind, job, analysis)
        seq = enqueue(store, lane, job, stage_args(spec, stage, details, state), root, stage)
        details.update(lane=lane.id, seq=seq)
        details.setdefault("queued_at", now_iso())
    if details.get("started_at"):
        job.status = "running"
        details["ahead"] = 0
        return
    ahead = ahead_of(lane, seq)
    details["ahead"] = ahead
    job.status = "queued"
    job.progress = {
        "step": f"{ahead} recording{'s' if ahead > 1 else ''} ahead" if ahead else "",
        "updated_at": now_iso(),
    }


# ---------------------------------------------------------------- what the Library shows

RECENT_S = 1800  # a machine that stopped this recently is still shown (how long it ran, its cost)


def _doing(details: dict[str, Any], progress: dict[str, Any] | None) -> str | None:
    """A recording's current step on a machine, in the Library's words, with its count when the
    machine reports one: "Finding who speaks when (embeddings: 12 of 40)"."""
    from .steps import GPU_SPLIT, PLANS

    steps = details.get("worker_steps") or []
    if not steps:
        return "Starting"
    name = str(steps[-1].get("name") or "")
    label = next((x.label for x in PLANS[GPU_SPLIT] if name.lower().startswith(x.starts)), name)
    # the machine's own words add only what the label doesn't say: "embeddings", a count
    detail = name.split(":", 1)[1].strip() if label != name and ":" in name else ""
    progress = progress or {}
    if progress.get("step") == name and progress.get("total"):
        done, total = progress.get("completed") or 0, progress["total"]
        count = f"{done:g} of {total:g} {progress.get('unit') or ''}".strip()
        detail = f"{detail}: {count}" if detail else count
    return f"{label} ({detail})" if detail else label


def machines(s: Session, tenant: Tenant) -> list[dict[str, Any]]:
    """The team's shared machines, working or recently stopped: what each is doing, its set-up
    steps, and its queue with each recording's state and current step."""
    from ..db.models import Run, Source
    from .remote_jobs import TERMINAL, elapsed_seconds

    settings = get_settings()
    since = _now() - timedelta(seconds=RECENT_S)
    rows = s.scalars(
        select(RemoteMediaJob)
        .join(Project)
        .where(Project.tenant_id == tenant.id, RemoteMediaJob.updated_at >= since)
        .order_by(RemoteMediaJob.created_at)
    )
    out = []
    for lane in rows:
        if not lane.state.get("lane"):
            continue
        stage = str(lane.state["stage"])
        details: dict[str, Any] = lane.state.get(stage, {})
        status = lane.progress or {}
        running, finished = status.get("running", {}), status.get("finished", {})
        items = []
        for item in lane.state.get("items", []):
            key = str(item["seq"])
            member = s.get(RemoteMediaJob, item["job"])
            run = s.get(Run, member.state.get("run_id")) if member is not None else None
            src = s.get(Source, run.source_id) if run is not None and run.source_id else None
            # the recording's own stage there (a CPU machine that analyses runs both)
            own = str(item.get("stage") or stage)
            mine: dict[str, Any] = member.state.get(own, {}) if member is not None else {}
            if item.get("cancelled") and key not in running:
                state, step = "cancelled", None
            elif key in finished or mine.get("ended_at"):
                ok = finished.get(key, {}).get("exit_code", 0) == 0 and mine.get("verified", True)
                state, step = ("done", None) if ok else ("failed", member.error if member else None)
            elif key in running:
                state, step = "working", _doing(mine, member.progress if member is not None else None)
            elif lane.status in TERMINAL:
                state, step = "not reached", None
            else:
                state, step = "waiting", None
            items.append(
                {
                    "seq": item["seq"],
                    "run_id": run.id if run is not None else None,
                    "source_id": src.id if src is not None else None,
                    "file_name": src.file_name if src is not None else item["job"],
                    "state": state,
                    "step": step,
                    "queued_at": item.get("queued_at"),
                    "started_at": running.get(key)
                    or (mine.get("started_at") if state != "waiting" else None),
                    "ended_at": finished.get(key, {}).get("ended_at") or mine.get("ended_at"),
                }
            )
        seconds = elapsed_seconds(details)
        if lane.status in TERMINAL:
            phase = "failed" if lane.status == "failed" else "stopped"
        elif lane.status in ("cleaning_up", "cancelling") or status.get("stopped_at"):
            phase = "stopping"
        elif not details.get("attempted_at") or not details.get("pod_id"):
            phase = "starting"
        elif not status:
            phase = "installing"
        elif any(i["state"] == "working" for i in items):
            phase = "working"
        else:
            phase = "idle"
        idle = _at(status["idle_since"]) if status.get("idle_since") and phase == "idle" else None
        out.append(
            {
                "id": lane.id,
                "stage": stage,
                "phase": phase,
                "machine": details.get("gpu_type")
                or (
                    f"{details.get('allocated_cores')} CPU cores" if details.get("allocated_cores") else None
                ),
                "jobs_at_once": jobs_at_once(stage, bool(lane.state.get("analysis"))),
                "analysis": bool(lane.state.get("analysis")),
                "requested_at": details.get("attempted_at"),
                "ready_at": status.get("started_at"),
                "ended_at": details.get("ended_at"),
                "seconds": round(seconds),
                "hourly_usd": details.get("quoted_hourly_usd"),
                "cost_usd": round(seconds / 3600 * float(details.get("quoted_hourly_usd") or 0), 3),
                "setup": [
                    {
                        "name": str(x.get("name")),
                        "started_at": x.get("started_at"),
                        "ended_at": x.get("ended_at"),
                    }
                    for x in details.get("steps", [])
                ],
                "stops_at": _iso(idle + timedelta(seconds=settings.remote_lane_idle_seconds))
                if idle
                else None,
                "error": lane.error,
                "items": items,
            }
        )
    return out
