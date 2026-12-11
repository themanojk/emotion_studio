"""Durable host coordinator for training UI jobs; never starts draft jobs."""

from __future__ import annotations

import fcntl
import logging
import time

from sqlalchemy import select

from ..core.settings import get_settings
from ..db import session_scope
from ..db.models import Project, Tenant, VoiceTrainingJob
from ..services.training import TERMINAL
from ..services.training_coordinator import reconcile

logger = logging.getLogger(__name__)


def main() -> None:
    """Run a single coordinator while isolated preparation and inference report progress."""
    settings = get_settings()
    folder = settings.training_runtime
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "coordinator.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        while True:
            with session_scope() as session:
                ids: list[tuple[int, str]] = []
                for tenant_id in session.scalars(select(Tenant.id)):
                    ids.extend(
                        (tenant_id, identity)
                        for identity in session.scalars(
                            select(VoiceTrainingJob.id)
                            .join(Project)
                            .where(Project.tenant_id == tenant_id, VoiceTrainingJob.status.not_in(TERMINAL))
                        )
                    )
            for tenant_id, identity in ids:
                try:
                    with session_scope() as session:
                        job = session.scalar(
                            select(VoiceTrainingJob)
                            .join(Project)
                            .where(VoiceTrainingJob.id == identity, Project.tenant_id == tenant_id)
                            .with_for_update()
                        )
                        if job:
                            reconcile(session, job)
                except Exception:
                    logger.exception("Training coordinator failed for job %s", identity)
            time.sleep(settings.training_poll_seconds)


if __name__ == "__main__":
    main()
