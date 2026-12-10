"""Worker entry point: `uv run dramatiq emotion_clips.worker.tasks --processes 1 --threads 1`.

One process, one thread: the sound, speaker and speech models stay loaded on one device and two
jobs never compete for it."""

from __future__ import annotations

import logging

import dramatiq

from . import broker  # noqa: F401  (sets the broker)

logger = logging.getLogger(__name__)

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


@dramatiq.actor(max_retries=0, time_limit=6 * HOURS)
def split(run_id: int) -> None:
    """Split a recording into single-speaker clips with their delivery tagged."""
    from ..services.split import run_split

    run_split(run_id)


def enqueue(kind: str, run_id: int) -> None:
    """Send a queued run to the worker."""
    actor = {"find": scan, "split": split}.get(kind, build)
    actor.send(run_id)
