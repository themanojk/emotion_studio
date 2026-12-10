"""Audio helpers: load, resample, list files, time formatting, model downloads.

Ported from the laugh prototype (build_laugh_dataset.py, laugh_speakers.py).
"""

from __future__ import annotations

import logging
import re
import urllib.request
from pathlib import Path

import numpy as np

logger = logging.getLogger(__name__)


def fetch(url: str, dest: Path, min_bytes: int = 1) -> None:
    if dest.exists() and dest.stat().st_size >= min_bytes:
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    logger.info("Downloading %s -> %s", url, dest)
    urllib.request.urlretrieve(url, tmp)
    tmp.replace(dest)


def resample(y: np.ndarray, sr: int, target: int) -> np.ndarray:
    if sr == target:
        return y
    import librosa

    return librosa.resample(y, orig_sr=sr, target_sr=target).astype(np.float32)


AUDIO_EXTS = {
    ".wav",
    ".mp3",
    ".m4a",
    ".flac",
    ".ogg",
    ".opus",
    ".webm",
    ".mp4",
    ".aac",
    ".wma",
    ".mkv",
    ".mov",
    ".aiff",
    ".aif",
}


def foreign_container(path: Path) -> bool:
    """An MP4/M4A (e.g. AAC from YouTube) or Matroska/WebM file, whatever its name says. libsndfile
    does not raise on these when they are named .mp3: it "decodes" a few frames of garbage, so
    they must go to ffmpeg by what they are, not by their suffix."""
    try:
        with path.open("rb") as f:
            head = f.read(12)
    except OSError:
        return False
    return head[4:8] == b"ftyp" or head[:4] == b"\x1a\x45\xdf\xa3"


def ffmpeg_decode(path: Path) -> tuple[np.ndarray, int]:
    """Decode the first audio stream at its own rate and channel count: (frames x channels, rate)."""
    import json
    import subprocess

    from ..core.settings import get_settings

    st = get_settings()
    info = json.loads(
        subprocess.run(
            [st.ffprobe_binary, "-v", "error", "-select_streams", "a:0", "-show_entries",
             "stream=sample_rate,channels", "-of", "json", str(path)],
            check=True, capture_output=True, timeout=120,
        ).stdout
    )["streams"][0]  # fmt: skip
    sr, ch = int(info["sample_rate"]), int(info["channels"])
    raw = subprocess.run(
        [st.ffmpeg_binary, "-nostdin", "-v", "error", "-i", str(path), "-map", "0:a:0", "-vn",
         "-c:a", "pcm_f32le", "-f", "f32le", "pipe:1"],
        check=True, capture_output=True, timeout=st.media_timeout_seconds,
    ).stdout  # fmt: skip
    return np.frombuffer(raw, dtype="<f4").reshape(-1, ch), sr


def load_audio(path: Path) -> tuple[np.ndarray, int]:
    if foreign_container(path):
        y, sr = ffmpeg_decode(path)
    else:
        try:
            import soundfile as sf

            y, sr = sf.read(str(path), dtype="float32", always_2d=False)
        except Exception:
            import librosa  # mp3 / m4a / mp4 / webm via ffmpeg

            y, sr = librosa.load(str(path), sr=None, mono=True)
    y = np.asarray(y, dtype=np.float32)
    if y.ndim > 1:
        y = y.mean(axis=1)
    return y, int(sr)


def list_audio(folder: Path, recursive: bool) -> list[Path]:
    it = folder.rglob("*") if recursive else folder.glob("*")
    return sorted(
        p for p in it if p.is_file() and p.suffix.lower() in AUDIO_EXTS and not p.name.startswith(".")
    )


def slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "_", text).strip("_")[:60] or "x"


def parse_time(t: str) -> float:
    """'17:09', '0:17:09', '1029' or '1029.5' -> seconds."""
    t = t.strip()
    parts = t.split(":")
    sec = 0.0
    for p in parts:
        sec = sec * 60 + float(p)
    return sec


def hhmmss(t: float) -> str:
    t = int(t)
    return f"{t // 3600:d}:{t % 3600 // 60:02d}:{t % 60:02d}"


def pick_device(requested: str) -> str:
    if requested != "auto":
        return requested
    try:
        import torch

        return "cuda" if torch.cuda.is_available() else "cpu"
    except ImportError:
        return "cpu"
