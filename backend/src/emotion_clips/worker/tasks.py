"""Worker entry point (make worker): two dramatiq workers, one thread each.

- queue "speakers": analyses and speaker splits (long: diarization of a whole recording)
- queue "default": scans and builds (minutes), so they never wait behind an hour-long split
One thread per worker: a job's models stay loaded on one device and two jobs of a kind never
compete for it. Each worker also runs job recovery (see services/jobs.py): every minute, lost
or orphaned jobs are sent again."""

from __future__ import annotations

import logging
import os
import signal
import threading
from pathlib import Path
from typing import Any

import dramatiq

from . import broker

logger = logging.getLogger(__name__)

SPEAKERS = "speakers"
HOURS = 3600 * 1000  # dramatiq time limits are in ms; a long recording takes a while


@dramatiq.actor(max_retries=0)
def ping(message: str = "ping") -> None:
    """Round trip check for the queue: `make worker-ping`."""
    logger.info("Worker received %s", message)


@dramatiq.actor(max_retries=0, time_limit=6 * HOURS)
def scan(run_id: int) -> None:
    """Score a recording and list its candidate moments."""
    from ..services.moments import run_scan

    run_scan(run_id)


@dramatiq.actor(max_retries=0, time_limit=6 * HOURS)
def build(run_id: int) -> None:
    """Cut clips from the yes-answered moments of a recording."""
    from ..services.moments import run_build

    run_build(run_id)


@dramatiq.actor(max_retries=0, time_limit=6 * HOURS, queue_name=SPEAKERS)
def split(run_id: int) -> None:
    """Split a recording into single-speaker clips with their delivery tagged."""
    from ..services.split import run_split

    run_split(run_id)


@dramatiq.actor(max_retries=0, time_limit=6 * HOURS, queue_name=SPEAKERS)
def analyse(run_id: int) -> None:
    """Analyse a recording: who speaks when, and the sound scores (saved for the other jobs)."""
    from ..services.analysis import run_analysis

    run_analysis(run_id)


def enqueue(kind: str, run_id: int) -> str:
    """Send a queued run to the worker. Returns "<queue>:<id>" of the message in Redis, so job
    recovery can tell whether it is still waiting there."""
    actor = {"find": scan, "split": split, "analyse": analyse}.get(kind, build)
    message = actor.send(run_id)
    return f"{message.queue_name}:{message.options.get('redis_message_id', message.message_id)}"


def waiting(message: str) -> bool:
    """Is this message still in its queue, or being worked on (not yet acknowledged)?"""
    queue, _, redis_id = message.partition(":")
    client = broker.broker.client
    return bool(client.hexists(f"dramatiq:{queue}.msgs", redis_id))


RECOVER_EVERY_S = 60.0


def code_version() -> float:
    """When the app's code last changed (newest .py file of the package)."""
    root = Path(__file__).resolve().parents[1]
    return max(f.stat().st_mtime for f in root.rglob("*.py"))


class Recovery(dramatiq.Middleware):
    """Runs in each worker process:
    - job recovery (services/jobs.py) once at start, when lost jobs are likeliest, then every
      minute. Two workers doing it at once is harmless: a database lock lets one do it, and a run
      is sent again only after its message is gone;
    - new code: when the app's code changed since the worker started and it has no job in hand,
      it asks dramatiq to reload it, so the worker never runs stale code (a stale worker set a
      speaker split aside as "undefined", which is how one got stuck)."""

    def __init__(self) -> None:
        self.busy = 0
        self.lock = threading.Lock()
        self.booted = code_version()

    def before_process_message(self, _broker: Any, _message: Any) -> None:
        with self.lock:
            self.busy += 1

    def after_process_message(
        self, _broker: Any, _message: Any, *, result: Any = None, exception: Any = None
    ) -> None:
        with self.lock:
            self.busy -= 1

    def after_skip_message(self, _broker: Any, _message: Any) -> None:
        with self.lock:
            self.busy -= 1

    def after_worker_boot(self, _broker: Any, _worker: Any) -> None:
        threading.Thread(target=self._loop, name="job-recovery", daemon=True).start()

    def _loop(self) -> None:
        stop = threading.Event()
        wait = 5.0  # soon after a start, then every minute
        while not stop.wait(wait):
            wait = RECOVER_EVERY_S
            self._recover()
            with self.lock:
                idle = self.busy == 0
            if idle and code_version() > self.booted:
                logger.info("the app's code changed: reloading the worker")
                os.kill(os.getppid(), signal.SIGHUP)  # dramatiq's parent restarts its workers
                return

    def _recover(self) -> None:
        from sqlalchemy import text

        from ..db import session_scope
        from ..services.jobs import recover

        try:
            with session_scope() as s:
                if s.get_bind().dialect.name == "postgresql" and not s.scalar(
                    text("SELECT pg_try_advisory_xact_lock(hashtext('job-recovery'))")
                ):
                    return  # the other worker is doing it
                recover(s, enqueue, waiting)
        except Exception:
            logger.exception("job recovery failed (it tries again in a minute)")


broker.broker.add_middleware(Recovery())
