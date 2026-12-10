"""Clip rows <-> contract records (one manifest.jsonl line each).

Key order follows the reference package exactly, so exported files diff cleanly against it.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db.models import Clip, DeliverySpan, Source, Speaker, User
from .contract import SCHEMA_VERSION

SCRIPT_POLICY = "Preserve exact words; model normalization is a separate versioned field"


def iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_iso(text: str | None) -> datetime | None:
    return datetime.fromisoformat(text.replace("Z", "+00:00")) if text else None


def _handle(u: User | None) -> str | None:
    return (u.handle or f"user-{u.id}") if u else None


WORD_KEYS = ("start_seconds", "end_seconds", "text", "probability", "origin")
SUGGESTION_KEYS = ("start_seconds", "end_seconds", "label", "origin", "reviewed")


def ordered(d: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    """Contract key order (Postgres JSONB does not keep the order objects were stored in)."""
    return {**{k: d[k] for k in keys if k in d}, **{k: v for k, v in d.items() if k not in keys}}


def package_paths(display: str) -> tuple[str, str]:
    """Where a clip's derived WAV and archive FLAC sit inside an export package."""
    return f"audio/{display}-24k.wav", f"audio/{display}-archive.flac"


def to_record(c: Clip) -> dict[str, Any]:
    src = c.source
    display = c.display_number
    wav_rel, archive_rel = package_paths(display)
    confirmed = c.speaker_status == "confirmed" and c.speaker is not None
    return {
        "schema_version": SCHEMA_VERSION,
        "clip_id": c.uid,
        "display_number": display,
        "source": {
            "source_id": src.sha256,
            "file_name": src.file_name,
            "sha256": src.sha256,
            "start_seconds": round(c.start_s, 3),
            "end_seconds": round(c.end_s, 3),
            "acquisition_record_ref": src.acquisition_record_ref,
            "original_unchanged": True,
        },
        "audio": {
            "path": wav_rel,
            "sha256": c.wav_sha256,
            "sample_rate_hz": c.wav_sample_rate,
            "channels": c.wav_channels,
            "bit_depth": c.wav_bit_depth,
            "duration_seconds": round(c.duration_s, 3),
            "original_capture_lossy": src.original_capture_lossy,
            "archive": None
            if c.archive_path is None
            else {
                "path": archive_rel,
                "sha256": c.archive_sha256,
                "sample_rate_hz": c.archive_sample_rate,
                "channels": c.archive_channels,
                "subtype": c.archive_subtype,
            },
            "transformations": list(c.transformations or []),
        },
        "speaker": {
            "speaker_id": c.speaker.key if confirmed and c.speaker else None,
            "assignment_status": c.speaker_status,
            "reviewer": _handle(c.speaker_reviewer),
        },
        "language": {
            "requested": list(c.language_requested or []),
            "verified": None if c.language_verified is None else list(c.language_verified),
            "script_policy": SCRIPT_POLICY,
        },
        "transcript": {
            "draft_text": c.draft_text,
            "verbatim_text": c.verbatim_text,
            "model_text": c.model_text,
            "status": c.transcript_status,
            "normalizer_version": c.normalizer_version,
            "words": [ordered(w, WORD_KEYS) for w in c.words or []],
        },
        "delivery": {
            "machine_suggestions": [ordered(m, SUGGESTION_KEYS) for m in c.machine_suggestions or []],
            "reviewed_spans": [
                {
                    "start_seconds": sp.start_s,
                    "end_seconds": sp.end_s,
                    "label": sp.label,
                    "intensity": sp.intensity,
                    "reviewer": _handle(sp.reviewer),
                    "reviewed_at": iso(sp.reviewed_at),
                }
                for sp in sorted(c.spans, key=lambda x: x.start_s)
            ],
        },
        "quality": {
            "peak_dbfs": c.peak_dbfs,
            "clipped_sample_fraction": c.clipped_sample_fraction,
            "short_under_two_seconds": c.duration_s < 2.0,
            "intelligible": c.intelligible,
            "complete_words": c.complete_words,
            "single_speaker": c.single_speaker,
            "own_laugh": c.own_laugh,
            "no_background_or_music": c.no_background_or_music,
            "no_audible_artifacts": c.no_audible_artifacts,
            "transcript_correct": c.transcript_correct,
            "channel_mix_reviewed": c.channel_mix_reviewed,
        },
        "rights": {
            "status": c.rights_status,
            "evidence_ref": c.rights_evidence_ref,
            "permitted_scope": c.rights_scope,
            "expiry": c.rights_expiry,
        },
        "split": c.split,
        "review": {
            "status": c.review_status,
            "reviewer": _handle(c.reviewer),
            "second_reviewer": _handle(c.second_reviewer),
            "reviewed_at": iso(c.reviewed_at),
            "revision": c.revision,
            "rejection_reasons": list(c.rejection_reasons or []),
            "training_eligible": c.training_eligible,
        },
    }


def user_by_handle(s: Session, tenant_id: int, handle: str | None) -> User | None:
    """Reviewer IDs in imported records map to users by handle; unknown ones become inactive
    placeholder users so the attribution is never lost."""
    if not handle:
        return None
    u = s.scalar(select(User).where(User.tenant_id == tenant_id, User.handle == handle))
    if u is None:
        u = User(
            tenant_id=tenant_id,
            email=f"{handle}@imported.invalid",
            name=handle,
            handle=handle,
            role="annotator",
            is_active=False,
        )
        s.add(u)
        s.flush()
    return u


def apply_record(s: Session, c: Clip, rec: dict[str, Any], tenant_id: int) -> None:
    """Copy a record's reviewable fields onto a clip row (audio fields are set by the caller)."""
    src: Source = c.source
    c.uid = rec["clip_id"]
    c.start_s, c.end_s = rec["source"]["start_seconds"], rec["source"]["end_seconds"]
    if rec["source"]["acquisition_record_ref"] and not src.acquisition_record_ref:
        src.acquisition_record_ref = rec["source"]["acquisition_record_ref"]
    a = rec["audio"]
    c.duration_s = a["duration_seconds"]
    c.wav_sha256, c.wav_sample_rate, c.wav_channels, c.wav_bit_depth = (
        a["sha256"],
        a["sample_rate_hz"],
        a["channels"],
        a["bit_depth"],
    )
    if a["original_capture_lossy"] is not None:
        src.original_capture_lossy = a["original_capture_lossy"]
    if a["archive"]:
        ar = a["archive"]
        c.archive_sha256, c.archive_sample_rate = ar["sha256"], ar["sample_rate_hz"]
        c.archive_channels, c.archive_subtype = ar["channels"], ar["subtype"]
    c.transformations = list(a["transformations"])
    sp = rec["speaker"]
    if sp["speaker_id"]:
        spk = s.scalar(
            select(Speaker).where(Speaker.project_id == src.project_id, Speaker.key == sp["speaker_id"])
        )
        if spk is None:
            spk = Speaker(project_id=src.project_id, key=sp["speaker_id"])
            s.add(spk)
            s.flush()
        c.speaker_id = spk.id
    c.speaker_status = sp["assignment_status"]
    c.speaker_reviewer = user_by_handle(s, tenant_id, sp["reviewer"])
    lang = rec["language"]
    c.language_requested, c.language_verified = list(lang["requested"]), lang["verified"]
    t = rec["transcript"]
    c.draft_text, c.verbatim_text, c.model_text = t["draft_text"], t["verbatim_text"], t["model_text"]
    c.transcript_status, c.normalizer_version = t["status"], t["normalizer_version"]
    c.words = [dict(w) for w in t["words"]]
    c.machine_suggestions = [dict(m) for m in rec["delivery"]["machine_suggestions"]]
    c.spans = [
        DeliverySpan(
            label=x["label"],
            start_s=x["start_seconds"],
            end_s=x["end_seconds"],
            intensity=x["intensity"],
            reviewer=user_by_handle(s, tenant_id, x["reviewer"]),
            reviewed_at=parse_iso(x["reviewed_at"]),
        )
        for x in rec["delivery"]["reviewed_spans"]
    ]
    q = rec["quality"]
    c.peak_dbfs, c.clipped_sample_fraction = q["peak_dbfs"], q["clipped_sample_fraction"]
    for k in (
        "intelligible",
        "complete_words",
        "single_speaker",
        "own_laugh",
        "no_background_or_music",
        "no_audible_artifacts",
        "transcript_correct",
        "channel_mix_reviewed",
    ):
        setattr(c, k, q[k])
    r = rec["rights"]
    c.rights_status, c.rights_evidence_ref = r["status"], r["evidence_ref"]
    c.rights_scope, c.rights_expiry = r["permitted_scope"], r["expiry"]
    c.split = rec["split"]
    rv = rec["review"]
    c.review_status, c.revision = rv["status"], rv["revision"]
    c.reviewer = user_by_handle(s, tenant_id, rv["reviewer"])
    c.second_reviewer = user_by_handle(s, tenant_id, rv["second_reviewer"])
    c.reviewed_at = parse_iso(rv["reviewed_at"])
    c.rejection_reasons = list(rv["rejection_reasons"])
    c.training_eligible = rv["training_eligible"]
