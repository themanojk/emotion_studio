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
import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.media import local_media
from ..core.settings import get_settings
from ..db import session_scope
from ..db.models import Clip, Project, Run, Source, Tenant, User
from ..pipeline.split import SplitOptions, clip_rows, reach_laughs, solo_pieces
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
    from ..cli import parse_args
    from ..pipeline.asr import VoskASR
    from ..pipeline.audio import load_audio, pick_device, resample
    from ..pipeline.detect import detect_laughs
    from ..pipeline.speakers import (
        EMB_SR,
        SpeakerEmbedder,
        attribute_laughs,
        build_diarizer,
        diarization_pct,
    )

    with _job(run_id, SPLIT) as (run, src, report):
        n_speakers = run.params.get("speakers")
        with session_scope() as s:
            fresh = s.get_one(Source, src.id)
            names = voice_names(fresh, 8)
            project = s.get_one(Project, fresh.project_id)
            auto = project.auto_approve
            tenant_id = project.tenant_id

        # first the audio as a whole (who speaks when), then the laughs within it
        report("reading the audio", 1)
        path = local_media(str(src.path))
        y, sr = load_audio(path)
        total = len(y) / sr
        argv = ["--input", str(path), "--permission", "--diarize-all"]
        if n_speakers:
            argv += ["--num-speakers", str(n_speakers)]
        args = parse_args(argv)  # type: ignore[no-untyped-call]
        device = pick_device(args.device)
        # checkpoints, next to the cached scores: a stopped or failed split carries on from them
        saved = cache_dir(src)
        saved.mkdir(parents=True, exist_ok=True)
        model_slug = re.sub(r"[^A-Za-z0-9]+", "-", str(args.diarization_model)).strip("-")
        turns_file = saved / f"split-turns-{model_slug}-{n_speakers or 'auto'}.json"
        raw: list[tuple[float, float, str]]
        if turns_file.is_file():
            report("who speaks: using the saved result", 35)
            raw = [(float(a), float(b), str(lab)) for a, b, lab in json.loads(turns_file.read_text())]
        else:
            report(f"finding who speaks across {total / 60:.0f} min (the longest step)", 3)
            diarizer = build_diarizer(args, SpeakerEmbedder(device), device)  # type: ignore[no-untyped-call]
            shown = {"at": -1}

            def diarizing(step: str, done: int, steps: int) -> None:
                share = diarization_pct(step, done, steps)
                if share > shown["at"]:
                    shown["at"] = share
                    report(
                        f"finding who speaks: {share}% of {total / 60:.0f} min", 3 + round(32 * share / 100)
                    )

            raw = diarizer(resample(y, sr, EMB_SR), num_speakers=n_speakers, progress=diarizing)
            _write_atomic(turns_file, json.dumps(raw))

        def scoring(step: str, pct: int | None = None) -> None:
            report(f"laughter: {step}", None if pct is None else 35 + round(pct * 0.1))

        probs = _scores(src, scoring)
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
        pieces = reach_laughs(solo_pieces(turns, o.overlap_margin_s, o.join_gap_s), turns, by_owner, o)
        pieces = [p for p in pieces if p["end"] - p["start"] >= o.min_s]
        report("loading the speech recogniser", 45)
        asr = VoskASR(args.vosk_model)
        rows = []
        asr_file = saved / f"split-asr-{asr.name}.jsonl"
        heard = _read_transcripts(asr_file)
        if heard:
            logger.info("%s: %d stretches already transcribed", src.file_name, len(heard))

        def transcribe(p: dict[str, Any]) -> list[dict[str, Any]]:
            done = heard.get(_stretch_key(p))
            if done is not None:
                return done
            words = asr.words(y[int(p["start"] * sr) : int(p["end"] * sr)], sr)
            return [{**w, "start": w["start"] + p["start"], "end": w["end"] + p["start"]} for w in words]

        # Vosk decodes on one core per recogniser and releases the GIL: transcribe stretches in
        # parallel, sharing one model, and cut them in order
        with ThreadPoolExecutor(max_workers=ASR_THREADS) as pool, asr_file.open("a", encoding="utf-8") as log:
            for i, (p, words) in enumerate(zip(pieces, pool.map(transcribe, pieces), strict=True), 1):
                if _stretch_key(p) not in heard:  # one line per stretch, written as it is heard
                    log.write(json.dumps({"key": _stretch_key(p), "words": words}, ensure_ascii=False) + "\n")
                    log.flush()
                if i == 1 or i % 5 == 0:
                    report(
                        f"transcribing and cutting: {i} of {len(pieces)} stretches",
                        45 + round(45 * i / len(pieces)),
                    )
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
        report(f"saving {len(rows)} clips", 90)
        _ingest(src.id, out, src.file_name, run_id, rows, auto, tenant_id, o.stats, report)
        logger.info("Split of %s: %s", src.file_name, o.stats)


def _stretch_key(p: dict[str, Any]) -> str:
    return f"{p['speaker']}@{p['start']:.2f}-{p['end']:.2f}"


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
