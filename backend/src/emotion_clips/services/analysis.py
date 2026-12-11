"""Analyse a recording once: who speaks when (the whole recording) and the frame scores of every
sound category (laughter first). Finding laughs, building clips and splitting by speaker all read
the saved result instead of working it out again.

Saved next to the score cache (services/moments.cache_dir, keyed by the audio's content):
- <category>.npy, music.npy, crowd.npy, audio16k.wav: the scores (services/moments._scores)
- split-turns-<diarization model>-<speakers>.json: [[start_s, end_s, label], ...]
The name of the turns file predates this module: splits made before it are reused as they are.
"""

from __future__ import annotations

import functools
import json
import logging
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
from sqlalchemy.orm import Session

from ..core.media import local_media
from ..db import session_scope
from ..db.models import Run, Source, Tenant, User
from .clips import ClipNotFoundError, require_writer
from .moments import (
    ANALYSE,
    Enqueue,
    _job,
    _queue,
    _scores,
    cache_dir,
    get_source,
    require_source_permission,
)

logger = logging.getLogger(__name__)

Report = Callable[[str, int | None], None]
Turns = list[tuple[float, float, str]]


def _speakers(src: Source) -> int | None:
    """How many people the uploader said speak in it, if they said."""
    return len(src.upload_speakers) or None


def diarization_args(n_speakers: int | None) -> Any:
    """The pipeline's own settings for finding who speaks (the same for every job)."""
    from ..cli import parse_args

    argv = ["--input", "-", "--permission", "--diarize-all"]
    if n_speakers:
        argv += ["--num-speakers", str(n_speakers)]
    return parse_args(argv)  # type: ignore[no-untyped-call]


@functools.cache
def _default_model() -> str:
    return str(diarization_args(None).diarization_model)


def turns_file(src: Source, n_speakers: int | None, model: str | None = None) -> Path:
    if model is None:
        model = _default_model()
    slug = re.sub(r"[^A-Za-z0-9]+", "-", model).strip("-")
    return cache_dir(src) / f"split-turns-{slug}-{n_speakers or 'auto'}.json"


def saved_turns(src: Source, n_speakers: int | None = None) -> Turns | None:
    """Who speaks when, if the recording was analysed (None if not)."""
    path = turns_file(src, n_speakers if n_speakers is not None else _speakers(src))
    if not path.is_file():
        return None
    return [(float(a), float(b), str(lab)) for a, b, lab in json.loads(path.read_text())]


def is_analysed(src: Source) -> bool:
    from ..core.categories import event_categories

    d = cache_dir(src)
    names = [c.name for c in event_categories()] + ["music", "crowd"]
    return saved_turns(src) is not None and all((d / f"{n}.npy").is_file() for n in names)


def who_speaks(
    src: Source, y: np.ndarray, sr: int, report: Report, n_speakers: int | None, lo: int, hi: int
) -> Turns:
    """Speaker turns of the whole recording: the saved ones, else worked out and saved. Progress
    is reported between lo% and hi%."""
    from ..pipeline.audio import pick_device, resample
    from ..pipeline.speakers import EMB_SR, SpeakerEmbedder, build_diarizer, diarization_pct

    args = diarization_args(n_speakers)
    path = turns_file(src, n_speakers, str(args.diarization_model))
    if path.is_file():
        report("who speaks: using the saved result", hi)
        return [(float(a), float(b), str(lab)) for a, b, lab in json.loads(path.read_text())]
    total = len(y) / sr
    report(f"finding who speaks across {total / 60:.0f} min (the longest step)", lo)
    device = pick_device(args.device)
    diarizer = build_diarizer(args, SpeakerEmbedder(device), device)  # type: ignore[no-untyped-call]
    shown = {"at": -1}

    def diarizing(step: str, done: int, steps: int) -> None:
        share = diarization_pct(step, done, steps)
        if share > shown["at"]:
            shown["at"] = share
            report(
                f"finding who speaks: {share}% of {total / 60:.0f} min", lo + round((hi - lo) * share / 100)
            )

    raw: Turns = diarizer(resample(y, sr, EMB_SR), num_speakers=n_speakers, progress=diarizing)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    tmp.write_text(json.dumps(raw), encoding="utf-8")
    tmp.replace(path)
    return raw


def voices(raw: Turns) -> dict[str, int]:
    """Each diarization label's voice number: voice 1 talks most."""
    talk: dict[str, float] = {}
    for a, b, lab in raw:
        talk[lab] = talk.get(lab, 0.0) + (b - a)
    return {lab: i for i, lab in enumerate(sorted(talk, key=lambda k: -talk[k]), 1)}


def who_laughed(raw: Turns, spans: list[tuple[float, float]]) -> list[dict[str, Any]]:
    """For each (start, end) in seconds: the voice most likely making the sound, how sure, and
    whether two voices are about as likely. Machine suggestions only; never a reviewed field."""
    from ..pipeline.speakers import attribute_laughs

    number = voices(raw)
    turns = [{"start": a, "end": b, "speaker": lab} for a, b, lab in raw if b - a > 0.05]
    laughs: list[dict[str, Any]] = [{"start": a, "end": b} for a, b in spans]
    attribute_laughs(laughs, turns)
    return [
        {
            "voice": number.get(lg["owner"]) if lg.get("owner") else None,
            "confidence": lg.get("owner_confidence"),
            "ambiguous": bool(lg.get("ambiguous")),
        }
        for lg in laughs
    ]


def start_analysis(s: Session, tenant: Tenant, source_id: int, user: User | None, enqueue: Enqueue) -> Run:
    """Queue the analysis of a recording (who speaks when, and the sound scores)."""
    require_writer(user)
    src = get_source(s, tenant, source_id)
    require_source_permission(src)
    if not src.path or not local_media(src.path).is_file():
        raise ClipNotFoundError(f"the audio of {src.file_name} is not on this machine")
    params = {"by": user.handle if user else None, "speakers": _speakers(src)}
    return _queue(s, src, ANALYSE, params, enqueue)


def run_analysis(run_id: int) -> None:
    """Worker side: who speaks across the whole recording, then the sound scores; both saved."""
    from ..pipeline.audio import load_audio

    with _job(run_id, ANALYSE) as (run, src, report):
        report("reading the audio", 1)
        assert src.path
        y, sr = load_audio(local_media(src.path))
        raw = who_speaks(src, y, sr, report, run.params.get("speakers"), 3, 60)

        def scoring(step: str, pct: int | None = None) -> None:
            report(f"sounds: {step}", None if pct is None else 60 + round(pct * 0.38))

        _scores(src, scoring)
        report("saving the analysis", 99)
        n = len(voices(raw))
        with session_scope() as s:
            r = s.get_one(Run, run_id)
            r.params = {**r.params, "voices": n, "turns": len(raw)}
        logger.info("Analysis of %s: %d voices, %d turns", src.file_name, n, len(raw))
