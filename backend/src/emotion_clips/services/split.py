"""Split a recording into single-speaker clips with their delivery tagged (see pipeline/split.py).

The worker diarizes the whole recording (told how many people the uploader named), names each
voice "Voice 1 · …" (merge it into the named speaker on the Speakers page once you've heard it),
transcribes every solo stretch, cuts it at pauses and suggests laughing and smiling spans. The
clips go through the same ingest as a build; with automatic approval on they are approved by
"auto" right away, with the usual 10% spot check."""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.media import local_media
from ..core.settings import get_settings
from ..db import session_scope
from ..db.models import Clip, Project, Run, Source, Tenant, User
from ..pipeline.split import plan_split
from .clips import ClipNotFoundError, require_writer
from .moments import (
    SPLIT,
    Enqueue,
    _job,
    _queue,
    _scores,
    cache_dir,
    get_source,
    require_source_permission,
)

logger = logging.getLogger(__name__)
ASR_THREADS = max(1, min(8, (os.cpu_count() or 2) - 2))
SAVE_BATCH = 25  # clips committed together while saving


def start_split(s: Session, tenant: Tenant, source_id: int, user: User | None, enqueue: Enqueue) -> Run:
    """Queue a speaker split of a recording."""
    require_writer(user)
    src = get_source(s, tenant, source_id)
    require_source_permission(src)
    if not src.path or not local_media(src.path).is_file():
        raise ClipNotFoundError(f"the audio of {src.file_name} is not on this machine")
    params = {"by": user.handle if user else None, "speakers": len(src.upload_speakers) or None}
    return _queue(s, src, SPLIT, params, enqueue)


def voice_names(src: Source, n: int) -> list[str]:
    """Placeholder names for the voices found, hinting at who the uploader said is speaking."""
    who = " or ".join(sp.name or sp.key for sp in src.upload_speakers)
    return [f"Voice {k} of #{src.seq}" + (f" ({who}?)" if who else "") for k in range(1, n + 1)]


def run_split(run_id: int) -> None:
    """Worker side of a split."""
    from ..pipeline.asr import VoskASR
    from ..pipeline.audio import load_audio
    from .analysis import diarization_args, who_speaks

    with _job(run_id, SPLIT) as (run, src, report):
        n_speakers = run.params.get("speakers")
        with session_scope() as s:
            fresh = s.get_one(Source, src.id)
            names = voice_names(fresh, 8)
            project = s.get_one(Project, fresh.project_id)
            auto = project.auto_approve
            tenant_id = project.tenant_id

        # first the audio as a whole (who speaks when, saved by an analysis), then the laughs in it
        report("reading the audio", 1)
        path = local_media(str(src.path))
        y, sr = load_audio(path)
        args = diarization_args(n_speakers)
        saved = cache_dir(src)  # checkpoints: a stopped or failed split carries on from them
        saved.mkdir(parents=True, exist_ok=True)
        raw = who_speaks(src, y, sr, report, n_speakers, 3, 35)

        def scoring(step: str, pct: int | None = None) -> None:
            report(f"laughter: {step}", None if pct is None else 35 + round(pct * 0.1))

        probs = _scores(src, scoring)
        report("loading the speech recogniser", 45)
        asr = VoskASR(args.vosk_model)
        asr_file = saved / f"split-asr-{asr.name}.jsonl"
        heard = _read_transcripts(asr_file)
        if heard:
            logger.info("%s: %d stretches already transcribed", src.file_name, len(heard))
        with asr_file.open("a", encoding="utf-8") as log:

            def keep(key: str, words: list[dict[str, Any]]) -> None:  # one line per stretch, as heard
                log.write(json.dumps({"key": key, "words": words}, ensure_ascii=False) + "\n")
                log.flush()

            plan = plan_split(
                raw,
                y,
                sr,
                probs,
                source_id=src.id,
                run_id=run_id,
                names=names,
                detect=detect_args(args),
                asr=asr,
                threads=ASR_THREADS,
                report=report,
                heard=heard,
                on_heard=keep,
            )
        rows, turns, stats = plan.rows, plan.turns, plan.stats
        for r in rows:
            r["source_file"] = src.file_name
        logger.info("%s: %d voices, %d clips", src.file_name, len(plan.voices), len(rows))
        out = get_settings().data / "build" / f"split-{run_id}"
        out.mkdir(parents=True, exist_ok=True)
        (out / "metadata.jsonl").write_text(
            "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8"
        )
        (out / "turns.json").write_text(json.dumps(turns), encoding="utf-8")
        report(f"saving {len(rows)} clips", 90)
        _ingest(src.id, out, src.file_name, run_id, rows, auto, tenant_id, stats, report)
        logger.info("Split of %s: %s", src.file_name, stats)


def detect_args(args: Any) -> dict[str, float]:
    """The laugh detector's settings a split uses (sent to a rented machine as they are)."""
    return {"threshold": args.threshold, "min_laugh": args.min_laugh, "merge_gap": args.merge_gap}


def _read_transcripts(path: Path) -> dict[str, list[dict[str, Any]]]:
    """Stretches transcribed by an earlier attempt (a cut-off last line is ignored)."""
    out: dict[str, list[dict[str, Any]]] = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                d = json.loads(line)
            except json.JSONDecodeError:
                continue
            out[d["key"]] = d["words"]
    return out


def _write_atomic(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".part")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _ingest(
    source_id: int,
    out: Path,
    rel_name: str,
    run_id: int,
    rows: list[dict[str, Any]],
    auto: bool,
    tenant_id: int,
    stats: dict[str, int],
    report: Callable[[str, int | None], None],
) -> None:
    """Save the clips in batches, each committed on its own: after a stop, the clips saved so far
    stay, and a new split skips them (a clip is known by its content address)."""
    from ..dataset.audio import load_native
    from ..dataset.auto import auto_approve_clips
    from ..db.ingest import record_build

    with session_scope() as s:
        path = s.get_one(Source, source_id).path
    native = load_native(local_media(str(path)))
    added = 0
    for k in range(0, len(rows), SAVE_BATCH):
        with session_scope() as s:
            src = s.get_one(Source, source_id)
            counts = record_build(s, src, out, rel_name, run_id, native=native, rows=rows[k : k + SAVE_BATCH])
        added += counts["new"]
        done = min(len(rows), k + SAVE_BATCH)
        report(f"saving clips: {done} of {len(rows)}", 90 + round(8 * done / max(1, len(rows))))
    with session_scope() as s:
        if auto:
            report("approving automatically", 99)
            drafts = s.scalars(
                select(Clip).where(Clip.source_id == source_id, Clip.review_status == "draft")
            ).all()
            split_drafts = [
                c for c in drafts if str((c.metrics or {}).get("build_id", "")).startswith("split")
            ]
            auto_approve_clips(s, split_drafts, tenant_id)
        r = s.get_one(Run, run_id)
        r.params = {**r.params, "found": stats.get("clips", 0), "added": added, "stats": stats}
