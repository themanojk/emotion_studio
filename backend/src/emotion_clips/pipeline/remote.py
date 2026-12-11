"""Overlap-aware interval planning and bounded audio preparation for remote jobs."""

from __future__ import annotations

import math
import subprocess
from collections import Counter, defaultdict
from pathlib import Path

from ..core.remote_contract import AnalysisOptions, Interval
from ..core.settings import get_settings


def single_speaker_intervals(turns: list[Interval], guard_ms: int = 0) -> list[Interval]:
    """Sweep ordinary diarization tracks; duplicate tracks of one speaker are not overlap."""
    edges = defaultdict(list)
    for turn in turns:
        if turn.speaker is None:
            raise ValueError("Speaker turns must have labels")
        edges[turn.start_ms].append((turn.speaker, 1))
        edges[turn.end_ms].append((turn.speaker, -1))
    active = Counter()
    previous = None
    spans = []
    for point in sorted(edges):
        labels = [label for label, count in active.items() if count > 0]
        if previous is not None and len(labels) == 1 and point > previous:
            if spans and spans[-1].end_ms == previous and spans[-1].speaker == labels[0]:
                spans[-1].end_ms = point
            else:
                spans.append(Interval(start_ms=previous, end_ms=point, speaker=labels[0]))
        for label, delta in edges[point]:
            active[label] += delta
        previous = point
    return [
        span.model_copy(update={"start_ms": span.start_ms + guard_ms, "end_ms": span.end_ms - guard_ms})
        for span in spans
        if span.end_ms - span.start_ms > 2 * guard_ms
    ]


def annotate_event(event: Interval, turns: list[Interval]) -> Interval:
    """Keep ownership unknown unless one detected speaker covers the complete event."""
    relevant = [t for t in turns if t.start_ms < event.end_ms and t.end_ms > event.start_ms]
    labels = {t.speaker for t in relevant}
    clean = single_speaker_intervals(relevant)
    covered_ms = sum(max(0, min(t.end_ms, event.end_ms) - max(t.start_ms, event.start_ms)) for t in clean)
    # Detect simultaneous speakers, not merely two consecutive speakers in one event.
    overlap = any(
        a.speaker != b.speaker
        and max(a.start_ms, b.start_ms, event.start_ms) < min(a.end_ms, b.end_ms, event.end_ms)
        for i, a in enumerate(relevant)
        for b in relevant[i + 1 :]
    )
    owner = next(iter(labels)) if len(labels) == 1 and covered_ms == event.end_ms - event.start_ms else None
    return event.model_copy(update={"speaker": owner, "overlap": overlap})


def plan_clips(spans: list[Interval], options: AnalysisOptions) -> list[Interval]:
    """Keep original offsets and split long spans into bounded, reviewable clips."""
    result = []
    for span in spans:
        if span.overlap:
            continue
        duration = span.end_ms - span.start_ms
        count = max(1, math.ceil(duration / options.max_clip_ms))
        for index in range(count):
            start = span.start_ms + duration * index // count
            end = span.start_ms + duration * (index + 1) // count
            if end - start >= options.min_clip_ms:
                result.append(span.model_copy(update={"start_ms": start, "end_ms": end}))
    return result


def decode_audio(source: Path, destination: Path, rate: int) -> None:
    """Decode once to seekable mono PCM; FFmpeg handles actual codec regardless of suffix."""
    subprocess.run(
        [
            get_settings().ffmpeg_binary,
            "-nostdin",
            "-v",
            "error",
            "-y",
            "-i",
            str(source),
            "-map",
            "0:a:0",
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(rate),
            "-c:a",
            "pcm_s16le",
            str(destination),
        ],
        check=True,
        capture_output=True,
        timeout=get_settings().media_timeout_seconds,
    )
