"""Write pipeline results into the database.

The pipeline (clips.py) still writes its working files (metadata.jsonl, clips/, registry.json)
into a build folder. After each file, `record_build` copies the clips into the library
(<data>/library/clips/<emotion>/<speaker>/) and records speakers, moments and clips, so the
database is the single place to count and export from. Re-running a build replaces that
source's clips from the same moments instead of adding duplicates.
"""

from __future__ import annotations

import json
import re
import shutil
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.settings import get_settings
from .models import ACCEPTED, DROPPED, KEPT, PENDING, REJECTED, Clip, Moment, Source, Speaker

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
        m.decision = ACCEPTED if yes else REJECTED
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


def _rel(p: Path) -> str:
    """Paths are stored relative to the data folder, so the folder can move."""
    try:
        return p.resolve().relative_to(get_settings().data.resolve()).as_posix()
    except ValueError:
        return str(p.resolve())


def record_build(
    s: Session,
    source: Source,
    build_dir: Path,
    rel_name: str,
    run_id: int | None,
    category: str = "laugh",
    library: Path | None = None,
) -> dict:
    """Record one source's clips from a finished build folder. Returns counts."""
    rows = _rows(build_dir, rel_name)
    # a rebuild of this source replaces its earlier clips for this category (and its neutral contrast)
    for old in s.scalars(
        select(Clip).where(Clip.source_id == source.id, Clip.emotion.in_([category, "neutral"]))
    ):
        s.delete(old)
    s.flush()
    counts = {"clips": 0, "neutral": 0, "moments": 0}
    for r in rows:
        laughing = bool(r.get("laugh_count"))
        emotion = category if laughing else "neutral"
        speaker = get_speaker(s, source.project_id, r.get("speaker"), r.get("speaker_name"))
        spk_dir = speaker.key if speaker else "unknown"
        dest = (library or get_settings().data / "library") / "clips" / emotion / spk_dir / f"{r['id']}.wav"
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(build_dir / r["clip"], dest)
        moments = []
        for lg in r.get("laughs") or []:
            at = lg.get("marked_at")
            abs_start = float(r["source_start"]) + float(lg["start"])
            key_s = float(at) if at is not None else abs_start
            m = find_moment(s, source.id, category, round(key_s * 1000))
            if m is None:
                m = Moment(
                    source_id=source.id,
                    category=category,
                    anchor_ms=round(key_s * 1000),
                    start_ms=round(key_s * 1000),
                    end_ms=0,
                    score=0.0,
                    origin="marked" if at is not None else "auto",
                    run_id=run_id,
                )
                s.add(m)
                counts["moments"] += 1
            if m.decision == PENDING:  # cut automatically: the prototype accepts every confident find
                m.decision, m.decided_by, m.decided_at = ACCEPTED, "auto", _now()
                m.decision_reason = "built automatically (no routing yet)"
            m.start_ms = round(abs_start * 1000)
            m.end_ms = round((float(r["source_start"]) + float(lg["end"])) * 1000)
            m.peak_ms = round(float(at) * 1000) if at is not None else m.peak_ms
            m.score = float(lg.get("peak") or m.score or 0.0)
            m.speaker_id = speaker.id if speaker else None
            m.owner_confidence = lg.get("owner_confidence")
            m.owner_ambiguous = bool(lg.get("ambiguous"))
            moments.append(m)
        events = [
            {"type": category, "kind": lg.get("type"), "start": lg["start"], "end": lg["end"]}
            for lg in r.get("laughs") or []
        ]
        s.add(
            Clip(
                clip_key=r["id"],
                source_id=source.id,
                run_id=run_id,
                speaker_id=speaker.id if speaker else None,
                emotion=emotion,
                emotion_score=r.get("laugh_peak") if laughing else None,
                start_s=float(r["source_start"]),
                end_s=float(r["source_end"]),
                duration_s=float(r["duration"]),
                audio_path=_rel(dest),
                transcript=r.get("transcript", ""),
                tagged_text=r.get("tagged", ""),
                tagged_detailed=r.get("tagged_detailed"),
                events=events,
                words=r.get("words") or [],
                asr_conf=r.get("asr_confidence"),
                other_speech=r.get("other_speech"),
                status=KEPT,
                moments=moments,
            )
        )
        counts["neutral" if not laughing else "clips"] += 1
    s.flush()
    return counts


def apply_edits(s: Session, edits: dict[str, dict], reviewer: str | None = None) -> int:
    """App edits {clip_key: {"keep": bool, "tagged": str}} -> clip status and text."""
    n = 0
    for key, e in edits.items():
        c = s.scalar(select(Clip).where(Clip.clip_key == key))
        if c is None:
            continue
        if "keep" in e:
            c.status = KEPT if e["keep"] else DROPPED
            c.drop_reason = None if e["keep"] else "unticked in review"
        if "tagged" in e and e["tagged"].strip() != c.tagged_text:
            c.tagged_text = e["tagged"].strip()
            c.transcript = re.sub(r"\s+", " ", TAG_RE.sub(" ", c.tagged_text)).strip()
            c.edited = True
        c.reviewed_by, c.reviewed_at = reviewer, _now()
        n += 1
    s.flush()
    return n
