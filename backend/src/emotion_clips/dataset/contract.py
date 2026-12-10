"""The dataset record contract (aayam-expressive-1.0).

config/dataset/field-contract.json and collection-rules.txt are the human-readable source;
the models below check every record before it is exported or imported, and `rule_problems`
checks the rules a schema cannot express (span overlap, gates for training eligibility).
"""

from __future__ import annotations

import json
from functools import lru_cache
from itertools import pairwise
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..core.settings import get_settings

SCHEMA_VERSION = "aayam-expressive-1.0"
SUGGESTION_LABEL = "laughter_candidate"

DeliveryLabel = Literal["neutral", "speaker_smiling", "speaker_laughing_words", "standalone_laughter"]
Intensity = Literal["subtle", "moderate", "strong"]


@lru_cache(maxsize=1)
def field_contract() -> dict[str, Any]:
    path = get_settings().contract_dir / "field-contract.json"
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SourceBlock(_Strict):
    source_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    file_name: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    start_seconds: float = Field(ge=0)
    end_seconds: float
    acquisition_record_ref: str | None
    original_unchanged: bool


class ArchiveBlock(_Strict):
    path: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    sample_rate_hz: int
    channels: int
    subtype: str


class AudioBlock(_Strict):
    path: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    sample_rate_hz: int
    channels: int
    bit_depth: int
    duration_seconds: float = Field(gt=0)
    original_capture_lossy: bool | None
    archive: ArchiveBlock | None
    transformations: list[str]


class SpeakerBlock(_Strict):
    speaker_id: str | None
    assignment_status: Literal["unreviewed", "confirmed"]
    reviewer: str | None


class LanguageBlock(_Strict):
    requested: list[str]
    verified: list[str] | None
    script_policy: str


class Word(_Strict):
    start_seconds: float
    end_seconds: float
    text: str
    probability: float | None
    origin: str


class TranscriptBlock(_Strict):
    draft_text: str
    verbatim_text: str | None
    model_text: str | None
    status: Literal["automatic_unreviewed", "corrected", "verified"]
    normalizer_version: str | None
    words: list[Word]


class Suggestion(_Strict):
    start_seconds: float
    end_seconds: float
    label: str
    origin: str
    reviewed: bool


class ReviewedSpan(_Strict):
    start_seconds: float = Field(ge=0)
    end_seconds: float
    label: DeliveryLabel
    intensity: Intensity | None
    reviewer: str | None
    reviewed_at: str


class DeliveryBlock(_Strict):
    machine_suggestions: list[Suggestion]
    reviewed_spans: list[ReviewedSpan]


class QualityBlock(_Strict):
    peak_dbfs: float | None
    clipped_sample_fraction: float | None
    short_under_two_seconds: bool
    intelligible: bool | None
    complete_words: bool | None
    single_speaker: bool | None
    own_laugh: bool | None
    no_background_or_music: bool | None
    no_audible_artifacts: bool | None
    transcript_correct: bool | None
    channel_mix_reviewed: bool | None


class RightsBlock(_Strict):
    status: Literal["pending", "approved", "rejected"]
    evidence_ref: str | None
    permitted_scope: str | None
    expiry: str | None


class ReviewBlock(_Strict):
    status: Literal["draft", "needs_correction", "approved", "rejected"]
    reviewer: str | None
    second_reviewer: str | None
    reviewed_at: str | None
    revision: int = Field(ge=1)
    rejection_reasons: list[str]
    training_eligible: bool


class Record(_Strict):
    schema_version: Literal["aayam-expressive-1.0"]
    clip_id: str
    display_number: str = Field(pattern=r"^\d+-\d+$")
    source: SourceBlock
    audio: AudioBlock
    speaker: SpeakerBlock
    language: LanguageBlock
    transcript: TranscriptBlock
    delivery: DeliveryBlock
    quality: QualityBlock
    rights: RightsBlock
    split: Literal["unassigned", "train", "validation", "test"]
    review: ReviewBlock


def eligibility_problems(rec: dict[str, Any], second_listener: bool = True) -> list[str]:
    """Why a record may not be used for training yet (empty list = every gate passes).
    `second_listener=False`: the project waived the second listener for expressive clips."""
    out = []
    if rec["review"]["status"] != "approved":
        out.append("review not approved")
    if rec["rights"]["status"] != "approved":
        out.append("rights not approved")
    if rec["speaker"]["assignment_status"] != "confirmed" or not rec["speaker"]["speaker_id"]:
        out.append("speaker not confirmed")
    if not rec["transcript"]["verbatim_text"]:
        out.append("no reviewed verbatim text")
    if not rec["language"]["verified"]:
        out.append("language not verified")
    if not rec["delivery"]["reviewed_spans"]:
        out.append("no reviewed delivery span")
    q = rec["quality"]
    for k in (
        "intelligible",
        "complete_words",
        "single_speaker",
        "no_background_or_music",
        "no_audible_artifacts",
        "transcript_correct",
    ):
        if q[k] is not True:
            out.append(f"quality check '{k}' not passed")
    labels = {sp["label"] for sp in rec["delivery"]["reviewed_spans"]}
    if labels & {"speaker_laughing_words", "standalone_laughter"} and q["own_laugh"] is not True:
        out.append("laugh ownership not confirmed")
    archive = rec["audio"]["archive"]
    if archive and archive["channels"] > 1 and q["channel_mix_reviewed"] is not True:
        out.append("channel mix not reviewed")
    if rec["split"] == "unassigned":
        out.append("no split assigned")
    # collection rules section 7: expressive examples need a second, different listener
    if labels - {"neutral"} and second_listener:
        rv = rec["review"]
        if not rv["second_reviewer"]:
            out.append("expressive span needs a second listener")
        elif rv["second_reviewer"] == rv["reviewer"]:
            out.append("second listener must be a different person")
    return out


def rule_problems(rec: dict[str, Any], second_listener: bool = True) -> list[str]:
    """Contract rules beyond field types."""
    out = []
    dur = rec["audio"]["duration_seconds"]
    src = rec["source"]
    if src["end_seconds"] <= src["start_seconds"]:
        out.append("source end_seconds must be after start_seconds")
    spans = sorted(rec["delivery"]["reviewed_spans"], key=lambda x: x["start_seconds"])
    for sp in spans:
        if not 0 <= sp["start_seconds"] < sp["end_seconds"] <= dur + 1e-6:
            out.append(f"span {sp['start_seconds']}-{sp['end_seconds']} outside 0-{dur}")
    for a, b in pairwise(spans):
        if b["start_seconds"] < a["end_seconds"] - 1e-6:
            out.append(f"spans overlap at {b['start_seconds']}")
    for w in rec["transcript"]["words"]:
        if w["end_seconds"] < w["start_seconds"]:
            out.append(f"word '{w['text']}' ends before it starts")
    if rec["review"]["training_eligible"]:
        out += [f"marked training_eligible but {p}" for p in eligibility_problems(rec, second_listener)]
    return out


def validate(rec: dict[str, Any], second_listener: bool = True) -> list[str]:
    """All problems with a record: schema errors first, then rule problems."""
    try:
        Record.model_validate(rec)
    except ValidationError as e:
        return [f"{'.'.join(str(x) for x in err['loc'])}: {err['msg']}" for err in e.errors()]
    return rule_problems(rec, second_listener)


SECOND_LISTENER_WAIVED = (
    "\n\nThis project: the second listener for expressive examples was waived by the project owner. "
    "Training-eligible records were checked by one listener; review.second_reviewer is null where "
    "no second listener checked a record.\n"
)
