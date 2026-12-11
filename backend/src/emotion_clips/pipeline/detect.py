"""Event detection with PANNs CNN14 (frame-level AudioSet scores, 100 per second).

Which AudioSet classes make up a category comes from categories.yaml, not from code.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import numpy as np

from ..core.categories import Category, event_categories
from .audio import fetch, resample

PANNS_DIR = Path.home() / "panns_data"


PANNS_LABELS_URL = "http://storage.googleapis.com/us_audioset/youtube_corpus/v1/csv/class_labels_indices.csv"


PANNS_CKPT_URL = "https://zenodo.org/record/3987831/files/Cnn14_DecisionLevelMax_mAP%3D0.385.pth?download=1"


MUSIC_LABELS = {"Music"}


CROWD_LABELS = {"Crowd", "Applause", "Cheering"}


SED_SR = 32000


SED_HOP = 320


SED_FPS = SED_SR // SED_HOP


SED_CHUNK_S = 60


class SoundDetector:
    """PANNs CNN14 (DecisionLevelMax). Gives one score per frame (100 per second) for every
    enabled event category in categories.yaml, plus music and crowd scores for the filters."""

    def __init__(self, device: str, categories: list[Category] | None = None):
        PANNS_DIR.mkdir(parents=True, exist_ok=True)
        # panns_inference fetches these with `wget`, which macOS doesn't ship; fetch them ourselves.
        fetch(PANNS_LABELS_URL, PANNS_DIR / "class_labels_indices.csv")
        ckpt = PANNS_DIR / "Cnn14_DecisionLevelMax.pth"
        fetch(PANNS_CKPT_URL, ckpt, min_bytes=int(3e8))
        from panns_inference import SoundEventDetection
        from panns_inference.config import labels

        self.sed = SoundEventDetection(checkpoint_path=str(ckpt), device=device)
        self.labels = list(labels)
        self.groups = class_indices(self.labels, categories if categories is not None else event_categories())
        if not (self.groups.get("music") and self.groups.get("crowd")):
            raise RuntimeError("Expected AudioSet classes not found in the label file")

    @property
    def laugh(self) -> list[int]:  # kept for code written against the prototype
        return self.groups["laugh"]

    def frame_scores(
        self, y: np.ndarray, sr: int, progress: Callable[[int, int], None] | None = None
    ) -> np.ndarray:
        """All 527 AudioSet scores per frame, analysed in 60 s pieces."""
        y32 = resample(y, sr, SED_SR)
        step = SED_CHUNK_S * SED_SR
        n = max(1, -(-len(y32) // step))
        parts = []
        for k, i in enumerate(range(0, len(y32), step)):
            if progress:
                progress(k, n)
            seg = y32[i : i + step]
            n_frames = max(1, len(seg) // SED_HOP)
            if len(seg) < SED_SR:  # model needs ~1 s minimum
                seg = np.pad(seg, (0, SED_SR - len(seg)))
            parts.append(self.sed.inference(seg[None, :])[0][:n_frames])
        return np.concatenate(parts) if parts else np.zeros((0, 527), dtype=np.float32)

    def frame_probs(
        self, y: np.ndarray, sr: int, progress: Callable[[int, int], None] | None = None
    ) -> dict[str, np.ndarray]:
        """{category name: score per frame, ..., "music": ..., "crowd": ...}"""
        return combine(self.frame_scores(y, sr, progress), self.groups)


def class_indices(labels: list[str], categories: list[Category]) -> dict[str, list[int]]:
    """Category -> AudioSet class indices. Unknown class names are an error, so a typo in
    categories.yaml is caught before anything runs."""
    index = {lb: i for i, lb in enumerate(labels)}
    groups: dict[str, list[int]] = {}
    for c in categories:
        missing = [x for x in c.classes if x not in index]
        if missing:
            raise ValueError(
                f"categories.yaml: '{c.name}' names unknown AudioSet classes: {', '.join(missing)}"
            )
        groups[c.name] = [index[x] for x in c.classes]
    groups["music"] = sorted(index[x] for x in MUSIC_LABELS if x in index)
    groups["crowd"] = sorted(index[x] for x in CROWD_LABELS if x in index)
    return groups


def combine(fw: np.ndarray, groups: dict[str, list[int]]) -> dict[str, np.ndarray]:
    """Each group's score per frame is the max of its classes."""
    return {
        name: (fw[:, idx].max(axis=1) if len(fw) else np.zeros(0, dtype=np.float32))
        for name, idx in groups.items()
    }


def _regions(mask: np.ndarray, prob: np.ndarray, min_dur: float, merge_gap: float) -> list[dict]:
    regs, start = [], None
    for i, v in enumerate(mask):
        if v and start is None:
            start = i
        elif not v and start is not None:
            regs.append([start, i])
            start = None
    if start is not None:
        regs.append([start, len(mask)])
    merged: list[list[int]] = []
    for a, b in regs:
        if merged and (a - merged[-1][1]) / SED_FPS <= merge_gap:
            merged[-1][1] = b
        else:
            merged.append([a, b])
    return [
        {
            "start": round(a / SED_FPS, 2),
            "end": round(b / SED_FPS, 2),
            "peak": round(float(prob[a:b].max()), 3),
        }
        for a, b in merged
        if (b - a) / SED_FPS >= min_dur
    ]


def detect_laughs(prob: np.ndarray, threshold: float, min_dur: float, merge_gap: float) -> list[dict]:
    """Light (50 ms) smoothing only, so short chuckles keep their peak."""
    if prob.size == 0:
        return []
    from scipy.ndimage import uniform_filter1d

    smooth = uniform_filter1d(prob.astype(np.float32), size=5, mode="nearest")
    return [dict(r, source="auto") for r in _regions(smooth >= threshold, prob, min_dur, merge_gap)]


def laughs_at(prob: np.ndarray, seconds: list[float], total: float) -> list[dict]:
    """Turn moments you marked (the start of the second the laugh is in) into laugh regions:
    find the laughter peak within -1.5 s .. +2.5 s and grow it while the score stays above
    40 % of that peak."""
    out = []
    for s in seconds:
        f0 = max(0, int((s - 1.5) * SED_FPS))
        f1 = min(len(prob), int((s + 2.5) * SED_FPS))
        if f1 <= f0:
            continue
        seg = prob[f0:f1]
        p = f0 + int(np.argmax(seg))
        floor = max(0.01, 0.4 * float(prob[p]))
        a = b = p
        while a > f0 and prob[a - 1] >= floor:
            a -= 1
        while b < f1 - 1 and prob[b + 1] >= floor:
            b += 1
        start, end = a / SED_FPS, (b + 1) / SED_FPS
        if end - start < 0.3:  # too short to cut: centre 0.3 s on the peak
            c = p / SED_FPS
            start, end = max(0.0, c - 0.15), min(total, c + 0.15)
        out.append(
            {
                "start": round(start, 2),
                "end": round(end, 2),
                "peak": round(float(prob[p]), 3),
                "source": "marked",
                "marked_at": round(s, 2),
            }
        )
    out.sort(key=lambda r: r["start"])
    merged: list[dict] = []
    for r in out:  # two marks on the same laugh -> one region
        if merged and r["start"] <= merged[-1]["end"]:
            merged[-1]["end"] = max(merged[-1]["end"], r["end"])
            merged[-1]["peak"] = max(merged[-1]["peak"], r["peak"])
        else:
            merged.append(r)
    return merged


def candidates(
    prob: np.ndarray, threshold: float, min_dur: float, limit: int = 40, gap_s: float = 5.0
) -> list[dict]:
    """Moments worth a listen, strongest first: every region over the threshold, then the
    strongest peaks below it (at least `gap_s` apart), up to `limit`. Quiet chuckles often score
    under any usable threshold, so the peaks are what a person marks from."""
    total = len(prob) / SED_FPS
    found = detect_laughs(prob, threshold, min_dur, 0.3)
    peaks = [(r["start"] + r["end"]) / 2 for r in found]
    out = [dict(r, below_threshold=False) for r in found]
    if len(out) < limit and prob.size:
        per_s = prob[: len(prob) // SED_FPS * SED_FPS].reshape(-1, SED_FPS).max(axis=1)
        for sec in np.argsort(-per_s):
            if len(out) >= limit or per_s[sec] <= 0.01:
                break
            f0 = int(sec) * SED_FPS
            t = (f0 + int(np.argmax(prob[f0 : f0 + SED_FPS]))) / SED_FPS
            if any(abs(t - p) < gap_s for p in peaks):
                continue
            peaks.append(t)
            # laughs_at looks from 1.5 s before to 2.5 s after: start it just before the peak
            out.extend(dict(r, below_threshold=True) for r in laughs_at(prob, [t - 0.5], total))
    out.sort(key=lambda r: -r["peak"])
    return out


class SavedScores:
    """A detector that gives back the scores a scan already saved (<dir>/<name>.npy, one per
    category plus music and crowd), so a build doesn't listen to the whole recording again.
    Falls back to the model (loaded only then) when they're missing or don't fit the audio."""

    def __init__(self, folder: Path, make_detector: Callable[[], SoundDetector]) -> None:
        self.folder = folder
        self.make_detector = make_detector
        self._detector: SoundDetector | None = None

    def frame_probs(
        self, y: np.ndarray, sr: int, progress: Callable[[int, int], None] | None = None
    ) -> dict[str, np.ndarray]:
        files = sorted(self.folder.glob("*.npy")) if self.folder.is_dir() else []
        saved = {f.stem: np.load(f) for f in files}
        frames = len(y) / sr * SED_FPS
        if "laugh" in saved and all(abs(len(p) - frames) <= SED_FPS for p in saved.values()):
            return saved
        if self._detector is None:
            self._detector = self.make_detector()
        return self._detector.frame_probs(y, sr, progress)
