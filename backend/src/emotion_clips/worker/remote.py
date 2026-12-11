"""CLI coordinator and pod entry point: python -m emotion_clips.worker.remote --help."""

from __future__ import annotations

import argparse
import logging
import threading
import time
from typing import Literal, cast

from ..core.settings import get_settings, remote_adc
from ..db import session_scope
from ..db.repo import get_tenant
from ..services.remote_jobs import create_job, get_job, reconcile_all, start_job
from ..services.remote_stages import run_stage

logger = logging.getLogger(__name__)


def main() -> None:
    """Coordinate outside pods; stage runs never receive database or RunPod credentials."""
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    submit = sub.add_parser("submit", help="Prepare a draft; no paid compute is launched")
    submit.add_argument("--source", required=True)
    submit.add_argument("--project-id", type=int, required=True)
    submit.add_argument("--authorized-media", action="store_true", required=True)
    start = sub.add_parser("start", help="Start paid GPU then CPU processing")
    start.add_argument("job_id")
    coordinate = sub.add_parser("coordinate", help="Run on a durable host outside the processing pods")
    coordinate.add_argument("--once", action="store_true")
    stage = sub.add_parser("stage", help="Container entry point")
    stage.add_argument("--spec", required=True)
    stage.add_argument("--stage", required=True, choices=["gpu", "cpu"])
    stage.add_argument("--attempt", required=True, type=int)
    stage.add_argument("--analysis-result", default="")
    stage.add_argument("--split", action="store_true", help="a Library split: the clip list only")
    lane = sub.add_parser("lane", help="A shared machine's entry point: its queue's recordings in turn")
    lane.add_argument("--root", required=True)
    lane.add_argument("--stage", required=True, choices=["gpu", "cpu"])
    lane.add_argument("--jobs", type=int, default=1)
    lane.add_argument("--idle", type=int, default=180)
    lane.add_argument("--until", required=True, help="stop taking recordings this late (ISO time)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    if args.command == "stage":
        with remote_adc():
            run_stage(
                args.spec,
                cast(Literal["gpu", "cpu"], args.stage),
                args.attempt,
                args.analysis_result,
                split=args.split,
            )
        return
    if args.command == "lane":
        from datetime import datetime

        from ..services.remote_lanes import run_lane

        with remote_adc():
            run_lane(args.root, args.stage, args.jobs, args.idle, datetime.fromisoformat(args.until))
        return
    if args.command in {"submit", "start"}:
        with session_scope() as session:
            tenant = get_tenant(session)
            if args.command == "submit":
                job = create_job(session, tenant, args.source, args.project_id, args.authorized_media)
            else:
                job = get_job(session, tenant, args.job_id, lock=True)
                start_job(job)
            print(f"{job.id}: {job.status}")
        return
    from ..services.remote_library import sync_all

    if args.once:
        reconcile_all()
        sync_all()
        return
    # Library jobs (their steps, and their results once verified) in a thread of their own:
    # bringing a split's clips in takes minutes, and the machines mustn't wait for it (a shared
    # machine with nothing new queued stops itself)
    threading.Thread(target=_sync_forever, name="library-sync", daemon=True).start()
    while True:
        reconcile_all()
        time.sleep(get_settings().remote_poll_seconds)


def _sync_forever() -> None:
    from ..services.remote_library import sync_all

    while True:
        try:
            sync_all()
        except Exception as exc:  # one bad pass mustn't end the Library's updates
            logger.error("Library sync pass failed (%s)", type(exc).__name__)
        time.sleep(get_settings().remote_poll_seconds)


if __name__ == "__main__":
    main()
