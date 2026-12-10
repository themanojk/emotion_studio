"""Split a recording into single-speaker clips with their delivery tagged (see pipeline/split.py).

The worker diarizes the whole recording (told how many people the uploader named), names each
voice "Voice 1 · …" (merge it into the named speaker on the Speakers page once you've heard it),
transcribes every solo stretch, cuts it at pauses and suggests laughing and smiling spans. The
clips go through the same ingest as a build; with automatic approval on they are approved by
"auto" right away, with the usual 10% spot check."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.media import local_media
from ..core.settings import get_settings
from ..db import session_scope
from ..db.models import Clip, Project, Run, Source, Tenant, User
from ..pipeline.split import SplitOptions, clip_rows, solo_pieces
from .clips import ClipNotFoundError, require_writer
from .moments import (
    SPLIT,
    Enqueue,
    _job,
    _queue,
    _scores,
    get_source,
    require_source_permission,
)

logger = logging.getLogger(__name__)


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
    from ..cli import parse_args
    from ..pipeline.asr import VoskASR
    from ..pipeline.audio import load_audio, pick_device, resample
    from ..pipeline.detect import detect_laughs
    from ..pipeline.speakers import EMB_SR, SpeakerEmbedder, attribute_laughs, build_diarizer

    with _job(run_id, SPLIT) as (run, src, report):
        n_speakers = run.params.get("speakers")
        with session_scope() as s:
            fresh = s.get_one(Source, src.id)
            names = voice_names(fresh, 8)
            project = s.get_one(Project, fresh.project_id)
            auto = project.auto_approve
            tenant_id = project.tenant_id

        def scoring(step: str, pct: int | None = None) -> None:
            report(step, None if pct is None else round(pct * 0.2))

        probs = _scores(src, scoring)
        report("reading the audio", 20)
        path = local_media(str(src.path))
        y, sr = load_audio(path)
        total = len(y) / sr
        argv = ["--input", str(path), "--permission", "--diarize-all"]
        if n_speakers:
            argv += ["--num-speakers", str(n_speakers)]
        args = parse_args(argv)  # type: ignore[no-untyped-call]
        device = pick_device(args.device)
        report(f"finding who speaks across {total / 60:.0f} min (the longest step)", 22)
        diarizer = build_diarizer(args, SpeakerEmbedder(device), device)  # type: ignore[no-untyped-call]
        raw = diarizer(resample(y, sr, EMB_SR), num_speakers=n_speakers)
        talk: dict[str, float] = {}
        for a, b, lab in raw:
            talk[lab] = talk.get(lab, 0.0) + (b - a)
        order = sorted(talk, key=lambda k: -talk[k])  # voice 1 talks most
        keys = {lab: f"src{src.id}-voice{i}" for i, lab in enumerate(order, 1)}
        voice_name = {keys[lab]: names[i] if i < len(names) else keys[lab] for i, lab in enumerate(order)}
        turns = [{"start": a, "end": b, "speaker": keys[lab]} for a, b, lab in sorted(raw) if b - a > 0.05]
        logger.info(
            "%s: %d voices (%s)",
            src.file_name,
            len(order),
            ", ".join(f"{voice_name[keys[k]]}: {talk[k] / 60:.1f} min" for k in order),
        )
        o = SplitOptions(laugh_threshold=args.threshold)
        laughs = detect_laughs(probs["laugh"], args.threshold, args.min_laugh, args.merge_gap)
        attribute_laughs(laughs, turns)
        by_owner: dict[str, list[dict[str, Any]]] = {}
        for lg in laughs:
            by_owner.setdefault(lg.get("owner") or "", []).append(lg)
        pieces = [p for p in solo_pieces(turns, o.overlap_margin_s) if p["end"] - p["start"] >= o.min_s]
        report("loading the speech recogniser", 40)
        asr = VoskASR(args.vosk_model)
        rows = []
        for i, p in enumerate(pieces, 1):
            if i == 1 or i % 5 == 0:
                report(
                    f"transcribing and cutting: {i} of {len(pieces)} stretches",
                    40 + round(50 * i / len(pieces)),
                )
            words = asr.words(y[int(p["start"] * sr) : int(p["end"] * sr)], sr)
            words = [{**w, "start": w["start"] + p["start"], "end": w["end"] + p["start"]} for w in words]
            for r in clip_rows(p, words, probs, by_owner, o):
                confs = [w["probability"] for w in r["words"] if w.get("probability") is not None]
                r.update(
                    id=f"split{run_id}_{round(r['source_start'] * 100):08d}",
                    speaker_name=voice_name[r["speaker"]],
                    source_file=src.file_name,
                    video_start=r["source_start"],
                    asr_engine=asr.name,
                    asr_confidence=round(sum(confs) / len(confs), 3) if confs else None,
                    owner_confidence=None,
                    owner_ambiguous=False,
                    hindi_prob=None,
                )
                rows.append(r)
        out = get_settings().data / "build" / f"split-{run_id}"
        out.mkdir(parents=True, exist_ok=True)
        (out / "metadata.jsonl").write_text(
            "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8"
        )
        (out / "turns.json").write_text(json.dumps(turns), encoding="utf-8")
        report(f"saving {len(rows)} clips", 92)
        _ingest(src.id, out, src.file_name, run_id, auto, tenant_id, o.stats)
        logger.info("Split of %s: %s", src.file_name, o.stats)


def _ingest(
    source_id: int, out: Path, rel_name: str, run_id: int, auto: bool, tenant_id: int, stats: dict[str, int]
) -> None:
    from ..dataset.auto import auto_approve_clips
    from ..db.ingest import record_build

    with session_scope() as s:
        src = s.get_one(Source, source_id)
        counts = record_build(s, src, out, rel_name, run_id)
        if auto:
            mine = s.scalars(select(Clip).where(Clip.source_id == source_id, Clip.run_id == run_id)).all()
            auto_approve_clips(s, list(mine), tenant_id)
        r = s.get_one(Run, run_id)
        r.params = {**r.params, "found": stats.get("clips", 0), "added": counts["new"], "stats": stats}
