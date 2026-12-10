"""Worker entry point: `dramatiq emotion_clips.worker.tasks` (make worker)."""

from __future__ import annotations

import logging

import dramatiq

from . import broker  # noqa: F401  (sets the broker)

logger = logging.getLogger(__name__)


@dramatiq.actor(max_retries=0)
def ping(message: str = "ping") -> None:
    """Round trip check for the queue: `make worker-ping`."""
    logger.info("Worker received %s", message)
