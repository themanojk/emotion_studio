"""Cut dataset audio from a source recording, the way the collection rules ask:

- archive extract: the source's native sample rate and channels, lossless FLAC (PCM 24);
- derived training WAV: explicit average of the channels to mono, resampled to 24 kHz,
  PCM 16-bit; no denoising, pitch or duration changes.

Both files get a SHA-256, and the derived WAV's peak and clipped-sample fraction are measured
(measurements, not a quality approval).
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

DERIVED_SR = 24000
DERIVED_SUBTYPE, DERIVED_BITS = "PCM_16", 16
ARCHIVE_SUBTYPE = "PCM_24"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def clip_uid(source_sha256: str, start_s: float, end_s: float) -> str:
    """source-<first 12 of sha>-speakerturn-<start ms, 7 digits>-<end ms, 7 digits>."""
    return f"source-{source_sha256[:12]}-speakerturn-{round(start_s * 1000):07d}-{round(end_s * 1000):07d}"


@dataclass
class NativeAudio:
    """A whole source decoded once: samples as (frames, channels) float32."""

    samples: np.ndarray
    sample_rate: int
    lossy: bool  # decoded from a lossy codec (mp3, aac, ...)

    @property
    def channels(self) -> int:
        return int(self.samples.shape[1])


LOSSLESS_EXTS = {".wav", ".flac", ".aif", ".aiff"}


def load_native(path: Path) -> NativeAudio:
    """Decode at the file's own rate and channel count (nothing mixed or resampled)."""
    from ..pipeline.audio import ffmpeg_decode, foreign_container

    if foreign_container(path):
        decoded, rate = ffmpeg_decode(path)
        return NativeAudio(np.ascontiguousarray(decoded, dtype=np.float32), rate, True)
    try:
        import soundfile as sf

        y, sr = sf.read(str(path), dtype="float32", always_2d=True)
    except Exception:
        import librosa  # formats libsndfile cannot read (m4a, mp4, ...): via ffmpeg

        y, sr = librosa.load(str(path), sr=None, mono=False)
        y = np.atleast_2d(y).T
    return NativeAudio(
        np.ascontiguousarray(y, dtype=np.float32), int(sr), path.suffix.lower() not in LOSSLESS_EXTS
    )


@dataclass
class ExtractedClip:
    wav_path: Path
    wav_sha256: str
    duration_s: float
    archive_path: Path
    archive_sha256: str
    archive_sample_rate: int
    archive_channels: int
    peak_dbfs: float | None
    clipped_sample_fraction: float
    transformations: list[str] = field(default_factory=list)


def _to_mono_24k(seg: np.ndarray, sr: int) -> tuple[np.ndarray, list[str]]:
    steps = []
    if seg.shape[1] > 1:
        mono = seg.mean(axis=1)
        steps.append(
            f"{'Stereo' if seg.shape[1] == 2 else f'{seg.shape[1]}-channel'} arithmetic average to mono; "
            "not source separation"
        )
    else:
        mono = seg[:, 0]
    if sr != DERIVED_SR:
        import soxr

        mono = soxr.resample(mono, sr, DERIVED_SR, quality="HQ")
        steps.append(
            f"Resampled to {DERIVED_SR} Hz and encoded PCM {DERIVED_BITS}-bit; "
            "no denoise, pitch or duration changes"
        )
    else:
        steps.append(
            f"Encoded PCM {DERIVED_BITS}-bit at {DERIVED_SR} Hz; no denoise, pitch or duration changes"
        )
    return np.asarray(mono, dtype=np.float32), steps


def measure(wav_path: Path) -> tuple[float | None, float]:
    """Peak in dBFS and the fraction of samples at full scale, read back from the written file."""
    import soundfile as sf

    data, _ = sf.read(str(wav_path), dtype="int16", always_2d=True)
    if data.size == 0:
        return None, 0.0
    a = np.abs(data.astype(np.int32))
    peak = int(a.max())
    peak_db = round(20 * math.log10(peak / 32768), 2) if peak else None
    clipped = round(float((a >= 32767).sum()) / a.size, 6)
    return peak_db, clipped


def extract(
    src: NativeAudio, start_s: float, end_s: float, wav_path: Path, archive_path: Path
) -> ExtractedClip:
    import soundfile as sf

    a, b = round(start_s * src.sample_rate), round(end_s * src.sample_rate)
    seg = src.samples[max(0, a) : min(len(src.samples), b)]
    if len(seg) == 0:
        raise ValueError(f"empty excerpt {start_s:.2f}-{end_s:.2f}s")
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    wav_path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(archive_path), seg, src.sample_rate, format="FLAC", subtype=ARCHIVE_SUBTYPE)
    steps = [
        (
            "Decoded lossy source and cut at native rate/channels; archived as FLAC PCM 24-bit "
            "(lossless copy of the decoded audio, not of the original capture)"
        )
        if src.lossy
        else "Cut at native rate/channels and archived as FLAC PCM 24-bit"
    ]
    mono, more = _to_mono_24k(seg, src.sample_rate)
    sf.write(str(wav_path), mono, DERIVED_SR, subtype=DERIVED_SUBTYPE)
    peak, clipped = measure(wav_path)
    return ExtractedClip(
        wav_path=wav_path,
        wav_sha256=sha256_file(wav_path),
        duration_s=round(len(mono) / DERIVED_SR, 3),
        archive_path=archive_path,
        archive_sha256=sha256_file(archive_path),
        archive_sample_rate=src.sample_rate,
        archive_channels=src.channels,
        peak_dbfs=peak,
        clipped_sample_fraction=clipped,
        transformations=steps + more,
    )
