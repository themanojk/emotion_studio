"""A recording's audio map: what is in it, second by second, for the recording page's visualiser.

Everything comes from what an analysis already saved (services/analysis.py, or a rented machine's,
services/remote_library.bring_in): the 16 kHz audio, who speaks when, and the sound model's frame
scores (laughter, music, crowd). Nothing is listened to again; the levels (loudness, silence, the
background noise floor, peaks at full scale) are measured from the 16 kHz audio here.

The whole recording is binned once and cached beside the analysis; a zoomed-in window is measured
on demand (a window of an hour-long recording reads in well under a second).
"""

from __future__ import annotations

import itertools
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.errors import UserError
from ..db.models import Clip, Source, Speaker, Tenant
from .moments import cache_dir, get_source

logger = logging.getLogger(__name__)

SR = 16000  # the analysis's audio16k.wav
FRAME_S = 0.05  # level measurements: 50 ms frames
SCORE_FPS = 100  # the sound model's frames (pipeline/detect.SED_FPS)
SILENCE_DB = -50.0  # quieter than this is silence
DIGITAL_SILENCE_DB = -90.0  # quieter than this is exact zeros, not noise
FULL_SCALE = 0.99  # a sample this close to full scale counts as a peak (clipping, likely)
FLOOR_WINDOW_S = 10.0  # the noise floor: the quietest frames of each 10 s
SCORE_ON = 0.3  # a sound counts as present when its score reaches this (laughter uses its own)
MAX_BINS = 4000
VERSION = 4
FFT = 1024  # the spectrum: 64 ms frames, up to 16 per bin, averaged
BANDS = 64  # log-spaced, 40 Hz to 8 kHz
SPECTRUM_DB = (-100.0, -10.0)  # the range the 0..255 values span

# the sound model's scores the map shows: file stem -> (label, colour, threshold)
SOUNDS: dict[str, tuple[str, str, float]] = {
    "laugh": ("Laughter", "#f5a623", 0.07),
    "music": ("Music", "#8b5cf6", SCORE_ON),
    "crowd": ("Crowd, applause, cheering", "#06b6d4", SCORE_ON),
}
SPEAKER_COLOURS = ["#3b82f6", "#22c55e", "#ef4444", "#eab308", "#ec4899", "#14b8a6", "#f97316", "#a855f7"]


@dataclass
class Window:
    start_s: float
    end_s: float
    bins: int

    @property
    def bin_s(self) -> float:
        return (self.end_s - self.start_s) / self.bins


def audio_path(src: Source) -> Path:
    path = cache_dir(src) / "audio16k.wav"
    if not path.is_file():
        raise UserError("Analyse this recording first: the audio map is drawn from its analysis")
    return path


def _turns(src: Source) -> list[tuple[float, float, str]]:
    """Who speaks when: the analysis for the recording's number of voices, else the newest saved."""
    from .analysis import saved_turns

    turns = saved_turns(src)
    if turns is None:
        files = sorted(cache_dir(src).glob("split-turns-*.json"), key=lambda p: p.stat().st_mtime)
        if not files:
            return []
        turns = [(float(a), float(b), str(lab)) for a, b, lab in json.loads(files[-1].read_text())]
    return sorted(turns)


def _names(s: Session, src: Source, turns: list[tuple[float, float, str]]) -> dict[str, dict[str, Any]]:
    """Each voice of the analysis, named after the speaker of the clips cut from its turns (when the
    recording has clips), else "Voice 1", "Voice 2" in order of first appearance."""
    order: list[str] = []
    for _, _, label in turns:
        if label not in order:
            order.append(label)
    clips = s.execute(
        select(Clip.start_s, Clip.end_s, Clip.speaker_id).where(
            Clip.source_id == src.id, Clip.is_current.is_(True), Clip.speaker_id.is_not(None)
        )
    ).all()
    votes: dict[str, dict[int, float]] = {label: {} for label in order}
    if clips:
        starts = np.array([t[0] for t in turns])
        for start, end, speaker_id in clips:
            if speaker_id is None:
                continue
            i = int(np.searchsorted(starts, end))
            for a, b, label in turns[max(0, i - 50) : i]:
                shared = min(b, end) - max(a, start)
                if shared > 0:
                    votes[label][speaker_id] = votes[label].get(speaker_id, 0.0) + shared
    out: dict[str, dict[str, Any]] = {}
    for k, label in enumerate(order):
        speaker = None
        if votes[label]:
            speaker = s.get(Speaker, max(votes[label], key=lambda i: votes[label][i]))
            while speaker is not None and speaker.merged_into_id:
                speaker = s.get(Speaker, speaker.merged_into_id)
        out[label] = {
            "label": label,
            "name": (speaker.name or speaker.key) if speaker is not None else f"Voice {k + 1}",
            "speaker_id": speaker.id if speaker is not None else None,
            "colour": SPEAKER_COLOURS[k % len(SPEAKER_COLOURS)],
        }
    return out


def _levels(path: Path, window: Window) -> dict[str, Any]:
    """Per bin: the peak and RMS sample, loudness (RMS, dBFS), the background noise floor (dBFS),
    the share of silence and of samples at full scale, and the spectrum; plus the whole window's
    frame levels for the summary."""
    import soundfile as sf

    with sf.SoundFile(path) as f:
        first = int(window.start_s * SR)
        f.seek(min(first, len(f)))
        y = f.read(max(0, int(window.end_s * SR) - first), dtype="float32")
    if y.ndim > 1:
        y = y.mean(axis=1)
    n = max(1, int(FRAME_S * SR))
    frames = len(y) // n
    rms = np.sqrt(np.mean(y[: frames * n].reshape(frames, n) ** 2, axis=1) + 1e-12) if frames else np.zeros(0)
    db = 20 * np.log10(rms + 1e-9)
    # the noise floor: per 10 s, the 10th percentile of the frame levels (pauses, room tone, hum);
    # digital silence (exact zeros) is no noise and is left out
    per = max(1, int(FLOOR_WINDOW_S / FRAME_S))
    floor = np.full(frames, DIGITAL_SILENCE_DB, dtype=np.float32)
    for i in range(0, frames, per):
        part_db = db[i : i + per]
        heard = part_db[part_db > DIGITAL_SILENCE_DB]
        if len(heard):
            floor[i : i + per] = np.percentile(heard, 10)
    edges = np.linspace(0, len(y), window.bins + 1).astype(int)
    fedges = np.linspace(0, frames, window.bins + 1).astype(int)
    peak, rmss, loud, noise, silence, clipped = [], [], [], [], [], []
    for b in range(window.bins):
        part = y[edges[b] : edges[b + 1]]
        fr = slice(fedges[b], max(fedges[b] + 1, fedges[b + 1]))
        peak.append(round(float(np.abs(part).max()) if len(part) else 0.0, 4))
        level = float(np.sqrt(np.mean(part.astype(np.float64) ** 2))) if len(part) else 0.0
        rmss.append(round(level, 4))
        loud.append(round(20 * np.log10(level + 1e-9), 1))
        noise.append(round(float(np.median(floor[fr])) if frames else -90.0, 1))
        silence.append(round(float(np.mean(db[fr] < SILENCE_DB)) if frames else 1.0, 3))
        clipped.append(int(np.sum(np.abs(part) >= FULL_SCALE)))
    return {
        "spectrum": _spectrum(y, window.bins),
        "peak": peak,
        "rms": rmss,
        "loudness_db": loud,
        "noise_db": noise,
        "silence": silence,
        "clipped": clipped,
        "_db": db,
        "_clipped_s": float(np.sum(np.abs(y) >= FULL_SCALE)) / SR,
    }


def _spectrum(y: np.ndarray, bins: int) -> dict[str, Any]:
    """How loud each pitch band is per bin (a coarse spectrogram): hum shows as a steady low line,
    hiss as a bright top, music as stacked harmonics. Values 0..255 span SPECTRUM_DB, one byte per
    band, bin after bin, base64."""
    import base64

    edges = np.geomspace(40, 8000, BANDS + 1)
    freqs = np.fft.rfftfreq(FFT, 1 / SR)
    lo = np.searchsorted(freqs, edges[:-1])
    hi = np.maximum(lo + 1, np.searchsorted(freqs, edges[1:]))
    hann = np.hanning(FFT).astype(np.float32)
    full_scale = (FFT / 4) ** 2  # a full-scale sine through the window
    span = np.linspace(0, max(0, len(y) - FFT), bins + 1)
    out = np.zeros((bins, BANDS), dtype=np.uint8)
    if len(y) < FFT:
        return {"bands_hz": [round(float(f)) for f in edges[:-1]], "db_range": list(SPECTRUM_DB), "data": ""}
    per = 16
    for first in range(0, bins, 200):  # 200 bins at a time: ~13 M samples
        last = min(bins, first + 200)
        starts = np.concatenate(
            [np.linspace(span[b], max(span[b], span[b + 1] - 1), per) for b in range(first, last)]
        ).astype(np.int64)
        frames = y[starts[:, None] + np.arange(FFT)] * hann
        power = np.abs(np.fft.rfft(frames, axis=1)) ** 2 / full_scale
        power = power.reshape(last - first, per, -1).mean(axis=1)
        cum = np.concatenate([np.zeros((len(power), 1)), np.cumsum(power, axis=1)], axis=1)
        band = (cum[:, hi] - cum[:, lo]) / (hi - lo)
        db = 10 * np.log10(band + 1e-12)
        low, high = SPECTRUM_DB
        out[first:last] = np.clip((db - low) / (high - low) * 255, 0, 255).astype(np.uint8)
    return {
        "bands_hz": [round(float(f)) for f in edges[:-1]],
        "db_range": list(SPECTRUM_DB),
        "data": base64.b64encode(out.tobytes()).decode(),
    }


def _scores(src: Source, window: Window) -> tuple[list[dict[str, Any]], dict[str, float]]:
    """The sound model's scores, the highest per bin, and the share of the window each is heard."""
    tracks, shares = [], {}
    for stem, (label, colour, on) in SOUNDS.items():
        path = cache_dir(src) / f"{stem}.npy"
        if not path.is_file():
            continue
        values = np.load(path, mmap_mode="r")
        part = np.asarray(
            values[int(window.start_s * SCORE_FPS) : int(window.end_s * SCORE_FPS)], dtype=np.float32
        )
        edges = np.linspace(0, len(part), window.bins + 1).astype(int)
        top = [round(float(part[a:b].max()), 3) if b > a else 0.0 for a, b in itertools.pairwise(edges)]
        tracks.append({"key": stem, "label": label, "colour": colour, "threshold": on, "values": top})
        shares[stem] = float(np.mean(part >= on)) if len(part) else 0.0
    return tracks, shares


def _speech(
    turns: list[tuple[float, float, str]], window: Window
) -> tuple[list[dict[str, Any]], list[dict[str, float]], float, float]:
    """The turns inside the window, where two voices overlap, and the share of speech and overlap."""
    inside: list[dict[str, Any]] = [
        {"start_s": max(a, window.start_s), "end_s": min(b, window.end_s), "label": lab}
        for a, b, lab in turns
        if b > window.start_s and a < window.end_s
    ]
    edges: list[tuple[float, int]] = []
    for t in inside:
        edges += [(t["start_s"], 1), (t["end_s"], -1)]
    overlaps: list[dict[str, float]] = []
    speaking, talking, both, since, last = 0, 0.0, 0.0, 0.0, window.start_s
    for at, step in sorted(edges):
        if speaking >= 1:
            talking += at - last
        if speaking >= 2:
            both += at - last
        if speaking < 2 <= speaking + step:
            since = at
        if speaking >= 2 > speaking + step and at - since > 0.05:
            overlaps.append({"start_s": round(since, 2), "end_s": round(at, 2)})
        speaking, last = speaking + step, at
    span = max(1e-6, window.end_s - window.start_s)
    return inside, overlaps, talking / span, both / span


def audio_map(
    s: Session,
    tenant: Tenant,
    source_id: int,
    start_s: float | None = None,
    end_s: float | None = None,
    bins: int = 1500,
) -> dict[str, Any]:
    """The map of a recording (or of start_s..end_s of it): levels, voices, sounds and a summary."""
    import soundfile as sf

    src = get_source(s, tenant, source_id)
    path = audio_path(src)
    duration = float(sf.info(path).duration)
    whole = start_s is None and end_s is None
    a = max(0.0, start_s or 0.0)
    b = min(duration, end_s if end_s is not None else duration)
    if b - a < 1.0:
        raise UserError("Pick at least a second of the recording")
    window = Window(a, b, max(50, min(MAX_BINS, bins, int((b - a) * 20))))
    cached = cache_dir(src) / f"audio-map-v{VERSION}-{window.bins}.json"
    turns = _turns(src)
    names = _names(s, src, turns)  # cheap, and speakers get renamed: never cached
    if whole and cached.is_file() and cached.stat().st_mtime >= path.stat().st_mtime:
        out: dict[str, Any] = json.loads(cached.read_text())
        out["voices"] = list(names.values())
        return out
    levels = _levels(path, window)
    sounds, shares = _scores(src, window)
    spans, overlaps, speech, overlap = _speech(turns, window)
    db = levels.pop("_db")
    clipped_s = levels.pop("_clipped_s")
    spoken = _mask(spans, window, len(db))
    talk_db = float(np.median(db[spoken])) if spoken.any() else None
    heard = db[db > DIGITAL_SILENCE_DB]
    floor_db = float(np.percentile(heard, 10)) if len(heard) else None  # the quietest tenth
    per_voice: dict[str, float] = {}
    for t in spans:
        per_voice[t["label"]] = per_voice.get(t["label"], 0.0) + t["end_s"] - t["start_s"]
    out = {
        "source_id": src.id,
        "duration_s": round(duration, 2),
        "start_s": round(a, 2),
        "end_s": round(b, 2),
        "bin_s": round(window.bin_s, 4),
        "levels": levels,
        "sounds": sounds,
        "turns": [{**t, "start_s": round(t["start_s"], 2), "end_s": round(t["end_s"], 2)} for t in spans],
        "overlaps": overlaps,
        "voices": list(names.values()),
        "summary": {
            "speech": round(speech, 4),
            "overlap": round(overlap, 4),
            "silence": round(float(np.mean(db < SILENCE_DB)) if len(db) else 0.0, 4),
            "laugh": round(shares.get("laugh", 0.0), 4),
            "music": round(shares.get("music", 0.0), 4),
            "crowd": round(shares.get("crowd", 0.0), 4),
            "noise_floor_db": round(floor_db, 1) if floor_db is not None else None,
            "speech_db": round(talk_db, 1) if talk_db is not None else None,
            "snr_db": round(talk_db - floor_db, 1) if talk_db is not None and floor_db is not None else None,
            "clipped_s": round(clipped_s, 3),
            "voice_seconds": {k: round(v, 1) for k, v in per_voice.items()},
        },
    }
    if whole:
        part = cached.with_name(cached.name + ".part")
        part.write_text(json.dumps(out))
        part.replace(cached)
    return out


def _mask(spans: list[dict[str, Any]], window: Window, frames: int) -> np.ndarray:
    """Which 50 ms frames of the window someone is speaking in."""
    mask = np.zeros(frames, dtype=bool)
    for t in spans:
        i = int((t["start_s"] - window.start_s) / FRAME_S)
        j = int((t["end_s"] - window.start_s) / FRAME_S)
        mask[max(0, i) : max(0, min(frames, j))] = True
    return mask
