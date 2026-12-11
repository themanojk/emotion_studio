"""Export remote candidates through the existing dataset contract without inventing reviews."""

from __future__ import annotations

from typing import Any

from ..core.remote_contract import Analysis, JobSpec
from ..dataset.contract import SCHEMA_VERSION, validate
from ..dataset.records import SCRIPT_POLICY


def annotation_record(
    spec: JobSpec, analysis: Analysis, record: dict[str, Any], number: int
) -> dict[str, Any]:
    """Match the app's annotation shape; automatic outputs remain draft candidates."""
    start, end = record["start_ms"] / 1000, record["end_ms"] / 1000
    duration = end - start
    words = []
    for word in record["transcript"].get("words", []):
        a, b = max(0.0, float(word["start"])), min(duration, float(word["end"]))
        if b > a:
            words.append(
                {
                    "start_seconds": round(a, 3),
                    "end_seconds": round(b, 3),
                    "text": word["word"],
                    "probability": word.get("conf"),
                    "origin": "Vosk automatic alignment",
                }
            )
    suggestions = []
    for event in record.get("events", []):
        a, b = max(start, event["start_ms"] / 1000), min(end, event["end_ms"] / 1000)
        if b > a:
            suggestions.append(
                {
                    "start_seconds": round(a - start, 3),
                    "end_seconds": round(b - start, 3),
                    "label": event["kind"] + "_candidate",
                    "origin": "PANNs CNN14",
                    "reviewed": False,
                }
            )
    output: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "clip_id": record["clip_id"],
        "display_number": f"{int(spec.job_id[:8], 16)}-{number}",
        "source": {
            "source_id": analysis.source_sha256,
            "file_name": spec.source.uri.rsplit("/", 1)[-1],
            "sha256": analysis.source_sha256,
            "start_seconds": start,
            "end_seconds": end,
            "acquisition_record_ref": None,
            "original_unchanged": True,
        },
        "audio": {
            "path": record["audio"]["uri"].removeprefix(spec.output_uri + "/"),
            "sha256": record["audio"]["sha256"],
            "sample_rate_hz": 16000,
            "channels": 1,
            "bit_depth": 16,
            "duration_seconds": duration,
            "original_capture_lossy": None,
            "archive": None,
            "transformations": [
                "Decoded to mono at 16000 Hz and cut to PCM 16-bit WAV for transcription; "
                "original source retained",
                "No denoising, pitch or duration changes; no native-rate archive was generated",
            ],
        },
        "speaker": {"speaker_id": None, "assignment_status": "unreviewed", "reviewer": None},
        "language": {"requested": ["hi"], "verified": None, "script_policy": SCRIPT_POLICY},
        "transcript": {
            "draft_text": record["transcript"].get("text", ""),
            "verbatim_text": None,
            "model_text": None,
            "status": "automatic_unreviewed",
            "normalizer_version": None,
            "words": words,
        },
        "delivery": {"machine_suggestions": suggestions, "reviewed_spans": []},
        "quality": {
            "peak_dbfs": None,
            "clipped_sample_fraction": None,
            "short_under_two_seconds": duration < 2,
            "intelligible": None,
            "complete_words": None,
            "single_speaker": None,
            "own_laugh": None,
            "no_background_or_music": None,
            "no_audible_artifacts": None,
            "transcript_correct": None,
            "channel_mix_reviewed": None,
        },
        "rights": {
            "status": "pending",
            "evidence_ref": "Uploader authorized media processing",
            "permitted_scope": None,
            "expiry": None,
        },
        "split": "unassigned",
        "review": {
            "status": "draft",
            "reviewer": None,
            "second_reviewer": None,
            "reviewed_at": None,
            "revision": 1,
            "rejection_reasons": [],
            "training_eligible": False,
        },
    }
    problems = validate(output)
    if problems:
        raise ValueError("Generated annotation violates dataset contract: " + "; ".join(problems))
    return output
