"""Write pipeline results into the database as dataset records.

The pipeline (clips.py) writes its working files (metadata.jsonl, clips/, registry.json) into a
build folder. After each file, `record_build` turns every row into a contract clip: it cuts the
archive FLAC (native rate and channels) and the 24 kHz mono WAV straight from the original
recording into <data>/library/<tenant>/<project>/audio/, measures and checksums them, and stores
the draft transcript, word timings, laughter suggestions and the proposed speaker. Machine
output never fills a reviewed field, and a rebuild never touches a clip someone has reviewed.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..dataset.audio import (
    ARCHIVE_SUBTYPE,
    DERIVED_BITS,
    DERIVED_SR,
    NativeAudio,
    clip_uid,
    extract,
    load_native,
)
from ..dataset.contract import SUGGESTION_LABEL
from ..dataset.package import data_abs, data_rel, library_dir
from ..dataset.records import package_paths
from .models import ACCEPTED, DRAFT, PENDING, REJECTED, Clip, Moment, Source, Speaker

logger = logging.getLogger(__name__)
DETECTOR_ORIGIN = {"laugh": "PANNs CNN14"}

MATCH_MS = 60  # a mark and a detected region within this many ms are the same moment
TAG_RE = re.compile(r"</?[a-z_]+>")


def _now() -> datetime:
    return datetime.now(UTC)


def find_moment(s: Session, source_id: int, category: str, ms: int) -> Moment | None:
    return s.scalar(
        select(Moment)
        .where(
            Moment.source_id == source_id,
            Moment.category == category,
            Moment.anchor_ms.between(ms - MATCH_MS, ms + MATCH_MS),
        )
        .order_by(Moment.id)
        .limit(1)
    )


def record_marks(
    s: Session,
    source: Source,
    marks: dict[float, bool],
    category: str = "laugh",
    reviewer: str | None = None,
    run_id: int | None = None,
    scores: dict[float, float] | None = None,
) -> list[Moment]:
    """Human answers: {seconds: True (is the emotion) / False (is not)}. Answers are kept even
    for moments that never become clips, so later calibration can learn from the No's too."""
    out = []
    for t, yes in sorted(marks.items()):
        ms = round(t * 1000)
        m = find_moment(s, source.id, category, ms)
        if m is None:
            m = Moment(
                source_id=source.id,
                category=category,
                anchor_ms=ms,
                start_ms=ms,
                end_ms=ms,
                peak_ms=ms,
                score=(scores or {}).get(t, 0.0),
                origin="marked",
                run_id=run_id,
            )
            s.add(m)
        decision = ACCEPTED if yes else REJECTED
        if m.decision == decision and m.decided_by is not None:
            # already decided so (in the app, by a person or by its score): keep who and why
            out.append(m)
            continue
        m.decision = decision
        m.decided_by, m.reviewer, m.decided_at = "human", reviewer, _now()
        m.decision_reason = "marked in review"
        out.append(m)
    s.flush()
    return out


def record_candidates(
    s: Session, source: Source, regions: list[dict], category: str, run_id: int | None
) -> int:
    """Detected regions as pending moments (existing ones keep their decision)."""
    n = 0
    for r in regions:
        ms = round(r["start"] * 1000)
        m = find_moment(s, source.id, category, ms)
        if m is None:
            s.add(
                Moment(
                    source_id=source.id,
                    category=category,
                    anchor_ms=ms,
                    start_ms=ms,
                    end_ms=round(r["end"] * 1000),
                    score=float(r.get("peak", 0.0)),
                    origin="auto",
                    decision=PENDING,
                    run_id=run_id,
                    music=r.get("music"),
                    crowd=r.get("crowd"),
                )
            )
            n += 1
    s.flush()
    return n


def get_speaker(s: Session, project_id: int, key: str | None, name: str | None) -> Speaker | None:
    if not key or key == "unknown":
        return None
    sp = s.scalar(select(Speaker).where(Speaker.project_id == project_id, Speaker.key == key))
    if sp is None:
        sp = Speaker(project_id=project_id, key=key, name=name or None)
        s.add(sp)
        s.flush()
    elif name and not sp.name:
        sp.name = name
    while sp.merged_into_id is not None:  # a person said this voice is another speaker
        sp = s.get_one(Speaker, sp.merged_into_id)
    return sp


def _rows(build_dir: Path, rel_name: str) -> list[dict]:
    meta = build_dir / "metadata.jsonl"
    if not meta.exists():
        return []
    rows = []
    for line in meta.read_text(encoding="utf-8").splitlines():
        if line.strip():
            r = json.loads(line)
            if r.get("source_file") == rel_name:
                rows.append(r)
    return rows


def _untouched(c: Clip) -> bool:
    """Nobody has reviewed or edited this clip yet, so the pipeline may redo it."""
    return c.review_status == DRAFT and c.revision == 1 and not c.spans and c.verbatim_text is None


def _overlaps(a0: float, a1: float, b0: float, b1: float) -> bool:
    """Two intervals are the same clip when they share more than half of the shorter one."""
    return min(a1, b1) - max(a0, b0) > 0.5 * min(a1 - a0, b1 - b0)


def _overlapping(s: Session, source_id: int, start: float, end: float, skip: list[Clip]) -> Clip | None:
    """The existing clip of this source that overlaps [start, end] the most, if any."""
    found = [
        c
        for c in s.scalars(
            select(Clip).where(Clip.source_id == source_id, Clip.start_s < end, Clip.end_s > start)
        )
        if c not in skip and _overlaps(start, end, c.start_s, c.end_s)
    ]
    return max(found, key=lambda c: min(end, c.end_s) - max(start, c.start_s), default=None)


def _words(r: dict, engine: str | None) -> list[dict[str, Any]]:
    origin = f"{(engine or 'ASR').capitalize()} automatic alignment"
    return [
        {
            "start_seconds": float(w["start"]),
            "end_seconds": float(w["end"]),
            "text": w["word"],
            "probability": w.get("probability"),
            "origin": origin,
        }
        for w in r.get("words") or []
    ]


def _suggestions(r: dict, category: str) -> list[dict[str, Any]]:
    return [
        {
            "start_seconds": round(float(lg["start"]), 3),
            "end_seconds": round(float(lg["end"]), 3),
            "label": SUGGESTION_LABEL if category == "laugh" else f"{category}_candidate",
            "origin": DETECTOR_ORIGIN.get(category, "detector"),
            "reviewed": False,
        }
        for lg in r.get("laughs") or []
    ]


def _link_moments(
    s: Session, source: Source, r: dict, category: str, run_id: int | None, speaker: Speaker | None
) -> list[Moment]:
    out = []
    for lg in r.get("laughs") or []:
        at = lg.get("marked_at")
        abs_start = float(r["source_start"]) + float(lg["start"])
        key_ms = round((float(at) if at is not None else abs_start) * 1000)
        m = find_moment(s, source.id, category, key_ms)
        if m is None:
            m = Moment(
                source_id=source.id,
                category=category,
                anchor_ms=key_ms,
                start_ms=key_ms,
                end_ms=key_ms,
                score=0.0,
                origin="marked" if at is not None else "auto",
                run_id=run_id,
            )
            s.add(m)
        m.start_ms = round(abs_start * 1000)
        m.end_ms = round((float(r["source_start"]) + float(lg["end"])) * 1000)
        m.peak_ms = round(float(at) * 1000) if at is not None else m.peak_ms
        m.score = float(lg.get("peak") or m.score or 0.0)
        m.speaker_id = speaker.id if speaker else None
        m.owner_confidence = lg.get("owner_confidence")
        m.owner_ambiguous = bool(lg.get("ambiguous"))
        out.append(m)
    return out


def record_build(
    s: Session,
    source: Source,
    build_dir: Path,
    rel_name: str,
    run_id: int | None,
    category: str = "laugh",
    native: NativeAudio | None = None,
) -> dict:
    """Record one source's clips from a finished build folder. Returns counts."""
    rows = _rows(build_dir, rel_name)
    counts = {
        "new": 0,
        "updated": 0,
        "kept_reviewed": 0,
        "duplicates": 0,
        "removed": 0,
        "with_suggestion": 0,
    }
    if not rows:
        return counts
    if native is None:
        if not source.path or not Path(source.path).exists():
            raise FileNotFoundError(f"original recording for source #{source.id} not found: {source.path}")
        native = load_native(Path(source.path))
    source.sample_rate = source.sample_rate or native.sample_rate
    source.channels = source.channels or native.channels
    source.duration_s = source.duration_s or round(len(native.samples) / native.sample_rate, 2)
    source.codec = source.codec or Path(source.path or rel_name).suffix.lstrip(".").lower() or None
    lib = library_dir(source.project)
    next_seq = (s.scalar(select(func.max(Clip.seq)).where(Clip.source_id == source.id)) or 0) + 1
    built: set[str] = set()
    claimed: list[Clip] = []  # clips this build has already produced or kept
    for r in rows:
        start, end = float(r["source_start"]), float(r["source_end"])
        if any(_overlaps(start, end, k.start_s, k.end_s) for k in claimed):
            # the build folder holds two rows for one moment (e.g. a marked run, then a full scan)
            counts["duplicates"] += 1
            continue
        uid = clip_uid(source.sha256, start, end)
        speaker = get_speaker(s, source.project_id, r.get("speaker"), r.get("speaker_name"))
        moments = _link_moments(s, source, r, category, run_id, speaker)
        c = s.scalar(select(Clip).where(Clip.source_id == source.id, Clip.uid == uid))
        if c is None:  # same moment cut with slightly different times: redo that clip in place
            c = _overlapping(s, source.id, start, end, claimed)
        if c is not None and not _untouched(c):
            counts["kept_reviewed"] += 1
            built.add(c.uid)
            claimed.append(c)
            continue
        built.add(uid)
        if c is None:
            c = Clip(uid=uid, source=source, seq=next_seq, start_s=start, end_s=end)
            next_seq += 1
            s.add(c)
            counts["new"] += 1
        else:
            c.uid, c.start_s, c.end_s = uid, start, end
            counts["updated"] += 1
        claimed.append(c)
        # rights were decided for the recording, by a person: the clip carries that decision
        c.rights_status, c.rights_evidence_ref = source.rights_status, source.rights_evidence_ref
        c.rights_scope, c.rights_expiry = source.rights_scope, source.rights_expiry
        wav_rel, archive_rel = package_paths(f"{source.seq}-{c.seq}")
        x = extract(native, start, end, lib / wav_rel, lib / archive_rel)
        c.run_id = run_id
        c.duration_s = x.duration_s
        c.wav_path, c.wav_sha256 = data_rel(x.wav_path), x.wav_sha256
        c.wav_sample_rate, c.wav_channels, c.wav_bit_depth = DERIVED_SR, 1, DERIVED_BITS
        c.archive_path, c.archive_sha256 = data_rel(x.archive_path), x.archive_sha256
        c.archive_sample_rate, c.archive_channels = x.archive_sample_rate, x.archive_channels
        c.archive_subtype = ARCHIVE_SUBTYPE
        c.transformations = x.transformations
        c.peak_dbfs, c.clipped_sample_fraction = x.peak_dbfs, x.clipped_sample_fraction
        c.speaker_id = speaker.id if speaker else None
        c.draft_text = r.get("transcript", "")
        c.words = _words(r, r.get("asr_engine"))
        c.machine_suggestions = _suggestions(r, category)
        c.metrics = {
            k: r.get(k)
            for k in (
                "laugh_peak",
                "laugh_types",
                "owner_confidence",
                "owner_ambiguous",
                "other_speech",
                "music",
                "crowd",
                "hindi_prob",
                "asr_confidence",
                "asr_engine",
            )
        } | {"build_id": r["id"], "build_dir": str(build_dir)}
        c.moments = moments
        counts["with_suggestion"] += bool(c.machine_suggestions)
    # clips an earlier build made that this build no longer produces, if nobody reviewed them
    for old in s.scalars(select(Clip).where(Clip.source_id == source.id, Clip.run_id.is_not(None))):
        if old.uid not in built and _untouched(old):
            for rel in (old.wav_path, old.archive_path):
                if rel:
                    data_abs(rel).unlink(missing_ok=True)
            s.delete(old)
            counts["removed"] += 1
    s.flush()
    logger.info(
        "%s: %d new clips, %d redone, %d reviewed kept, %d duplicates skipped, %d removed"
        " (%d with a laughter suggestion)",
        rel_name,
        counts["new"],
        counts["updated"],
        counts["kept_reviewed"],
        counts["duplicates"],
        counts["removed"],
        counts["with_suggestion"],
    )
    return counts


def apply_edits(s: Session, edits: dict[str, dict], reviewer: str | None = None) -> int:
    """Edits from the legacy review page, keyed by the build row id: {"keep": bool, "tagged": str}.
    Unticking rejects the clip; edited text becomes the corrected verbatim text (tags removed)."""
    from ..dataset.review import revise

    by_build = {c.metrics.get("build_id"): c for c in s.scalars(select(Clip)) if c.metrics}
    n = 0
    for key, e in edits.items():
        c = by_build.get(key)
        if c is None:
            continue

        def change(c: Clip = c, e: dict = e) -> None:
            if "keep" in e:
                if not e["keep"]:
                    c.review_status, c.rejection_reasons = REJECTED, ["unticked in review"]
                elif c.review_status == REJECTED:
                    c.review_status, c.rejection_reasons = DRAFT, []
            if "tagged" in e:
                text = re.sub(r"\s+", " ", TAG_RE.sub(" ", e["tagged"])).strip()
                if text and text != (c.verbatim_text or c.draft_text):
                    c.verbatim_text, c.transcript_status = text, "corrected"

        revise(s, c, None, f"legacy review by {reviewer or 'unknown'}", change)
        n += 1
    s.flush()
    return n
