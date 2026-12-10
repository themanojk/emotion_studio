"""Audio helpers: load, resample, list files, time formatting, model downloads.

Ported from the laugh prototype (build_laugh_dataset.py, laugh_speakers.py).
"""
from __future__ import annotations

import re
import time
import urllib.request
from pathlib import Path

import numpy as np


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def fetch(url: str, dest: Path, min_bytes: int = 1) -> None:
    if dest.exists() and dest.stat().st_size >= min_bytes:
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    log(f"Downloading {url}\n           -> {dest}")
    urllib.request.urlretrieve(url, tmp)
    tmp.replace(dest)


def resample(y: np.ndarray, sr: int, target: int) -> np.ndarray:
    if sr == target:
        return y
    import librosa
    return librosa.resample(y, orig_sr=sr, target_sr=target).astype(np.float32)


AUDIO_EXTS = {".wav", ".mp3", ".m4a", ".flac", ".ogg", ".opus", ".webm", ".mp4", ".aac",
              ".wma", ".mkv", ".mov", ".aiff", ".aif"}


def load_audio(path: Path) -> tuple[np.ndarray, int]:
    try:
        import soundfile as sf
        y, sr = sf.read(str(path), dtype="float32", always_2d=False)
    except Exception:
        import librosa   # mp3 / m4a / mp4 / webm via ffmpeg
        y, sr = librosa.load(str(path), sr=None, mono=True)
    y = np.asarray(y, dtype=np.float32)
    if y.ndim > 1:
        y = y.mean(axis=1)
    return y, int(sr)


def list_audio(folder: Path, recursive: bool) -> list[Path]:
    it = folder.rglob("*") if recursive else folder.glob("*")
    return sorted(p for p in it if p.is_file() and p.suffix.lower() in AUDIO_EXTS
                  and not p.name.startswith("."))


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
