"""Split a whole recording into single-speaker clips and tag each one's delivery.

Unlike a build (which cuts clips around laughs), a split covers all the speech: every speaker
turn is transcribed and cut at pauses into clips of a few seconds, and each clip gets machine
suggestions for where it is laughed (the laughter detector) or smiled (a weaker laughter band:
a guess, see `smiles_in`). Overlapping speech is left out, so every clip has one voice."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np

from .detect import SED_FPS
from .speakers import overlap


@dataclass
class SplitOptions:
    target_s: float = 8.0  # cut at the first pause after this long
    max_s: float = 15.0  # never longer
    min_s: float = 2.0  # never shorter
    min_words: int = 2
    pause_s: float = 0.2  # a gap between words this long is a place to cut
    break_s: float = 1.0  # a gap this long always ends a clip
    overlap_margin_s: float = 0.1  # kept away from other speakers' turns
    laugh_threshold: float = 0.07  # the laugh category threshold
    smile_band: float = 0.4  # smile guess: laughter score >= this share of the threshold
    min_smile_s: float = 0.5
    max_music: float = 0.4
    max_crowd: float = 0.3
    stats: dict[str, int] = field(default_factory=dict)

    def count(self, key: str) -> None:
        self.stats[key] = self.stats.get(key, 0) + 1


def solo_pieces(turns: list[dict], margin: float, merge_gap: float = 0.5) -> list[dict]:
    """Each speaker's speech with every moment someone else also speaks cut out.
    Consecutive turns of one speaker closer than `merge_gap` are joined first."""
    joined: list[dict] = []
    last: dict[str, dict] = {}
    for t in sorted(turns, key=lambda x: x["start"]):
        prev = last.get(t["speaker"])
        if prev is not None and t["start"] - prev["end"] <= merge_gap:
            prev["end"] = max(prev["end"], t["end"])
        else:
            last[t["speaker"]] = dict(t)
            joined.append(last[t["speaker"]])
    out = []
    for t in joined:
        pieces = [(t["start"], t["end"])]
        for o in turns:
            if o["speaker"] == t["speaker"] or o["end"] <= t["start"] or o["start"] >= t["end"]:
                continue
            a, b = o["start"] - margin, o["end"] + margin
            pieces = [p for x0, x1 in pieces for p in ((x0, min(x1, a)), (max(x0, b), x1)) if p[1] - p[0] > 0]
        out += [{"start": a, "end": b, "speaker": t["speaker"]} for a, b in pieces]
    return sorted(out, key=lambda x: x["start"])


def cut_at_pauses(
    words: list[dict], lo: float, hi: float, o: SplitOptions
) -> list[tuple[float, float, list[dict]]]:
    """Group a piece's words (absolute times) into clips: start at a word, end at the first pause
    after `target_s`, always at a long gap or before `max_s`. Bounds pad the words a little but
    stay inside [lo, hi]."""
    clips: list[tuple[float, float, list[dict]]] = []
    i = 0
    while i < len(words):
        j = i
        while j + 1 < len(words):
            gap = words[j + 1]["start"] - words[j]["end"]
            length = words[j]["end"] - words[i]["start"]
            if gap >= o.break_s or words[j + 1]["end"] - words[i]["start"] > o.max_s:
                break
            if length >= o.target_s and gap >= o.pause_s:
                break
            j += 1
        group = words[i : j + 1]
        a = max(lo, group[0]["start"] - 0.15, words[i - 1]["end"] if i else lo)
        b = min(hi, group[-1]["end"] + 0.25, words[j + 1]["start"] if j + 1 < len(words) else hi)
        if b - a < o.min_s:
            o.count("too_short")
        elif len(group) < o.min_words:
            o.count("few_words")
        else:
            clips.append((a, b, group))
        i = j + 1
    return clips


def _bands(
    prob: np.ndarray, t0: float, t1: float, lo: float, hi: float | None, min_s: float
) -> list[list[float]]:
    """Runs (absolute seconds) in [t0, t1] where lo <= score (< hi), at least min_s long."""
    f0, f1 = max(0, int(t0 * SED_FPS)), min(len(prob), int(t1 * SED_FPS))
    if f1 <= f0:
        return []
    p = prob[f0:f1]
    mask = p >= lo if hi is None else (p >= lo) & (p < hi)
    runs, start = [], None
    for k, on in enumerate(np.append(mask, False)):
        if on and start is None:
            start = k
        elif not on and start is not None:
            if (k - start) / SED_FPS >= min_s:
                runs.append([(f0 + start) / SED_FPS, (f0 + k) / SED_FPS])
            start = None
    return runs


def laughs_in(prob: np.ndarray, t0: float, t1: float, o: SplitOptions) -> list[list[float]]:
    return _bands(prob, t0, t1, o.laugh_threshold, None, 0.1)


def smiles_in(prob: np.ndarray, t0: float, t1: float, o: SplitOptions) -> list[list[float]]:
    """A guess, not a detector: there is no smile model, so sustained laughter scores just under
    the laugh threshold (a lighter, smiling delivery often scores there) are offered as smiling.
    A listener should check these more than the laughs."""
    return _bands(prob, t0, t1, o.smile_band * o.laugh_threshold, o.laugh_threshold, o.min_smile_s)


def clip_rows(
    piece: dict,
    words: list[dict],
    probs: dict[str, np.ndarray],
    laughs_by_owner: dict[str, list[dict]],
    o: SplitOptions,
) -> list[dict[str, Any]]:
    """The clips of one single-speaker piece, as build-style rows (times relative to the clip,
    except source_start/source_end)."""
    rows = []
    for a, b, group in cut_at_pauses(words, piece["start"], piece["end"], o):
        f0, f1 = int(a * SED_FPS), int(b * SED_FPS)
        music = float(probs["music"][f0:f1].mean()) if f1 > f0 else 0.0
        crowd = float(probs["crowd"][f0:f1].mean()) if f1 > f0 else 0.0
        if music > o.max_music or crowd > o.max_crowd:
            o.count("noisy")
            continue
        others = [
            lg
            for spk, lgs in laughs_by_owner.items()
            if spk != piece["speaker"]
            for lg in lgs
            if overlap(a, b, lg["start"], lg["end"]) > 0.3
        ]
        if others:
            o.count("other_laughs")
            continue
        own = [[x0, x1] for x0, x1 in laughs_in(probs["laugh"], a, b, o)]
        smiles = [
            s for s in smiles_in(probs["laugh"], a, b, o) if not any(overlap(*s, *lg) > 0 for lg in own)
        ]
        rel_words = [
            {
                "start": round(w["start"] - a, 2),
                "end": round(w["end"] - a, 2),
                "word": w["word"],
                "probability": w.get("probability"),
            }
            for w in group
        ]
        laughs = []
        for x0, x1 in own:
            spoken = any(overlap(x0 - a, x1 - a, w["start"], w["end"]) > 0 for w in rel_words)
            f = probs["laugh"][int(x0 * SED_FPS) : max(int(x0 * SED_FPS) + 1, int(x1 * SED_FPS))]
            laughs.append(
                {
                    "start": round(x0 - a, 2),
                    "end": round(x1 - a, 2),
                    "peak": round(float(f.max()), 3) if f.size else 0.0,
                    "type": "speech_laugh" if spoken else "laugh",
                }
            )
        o.count("clips")
        o.count("laughing" if laughs else "smiling" if smiles else "neutral")
        rows.append(
            {
                "kind": "split",
                "speaker": piece["speaker"],
                "transcript": " ".join(w["word"] for w in group),
                "duration": round(b - a, 2),
                "source_start": round(a, 2),
                "source_end": round(b, 2),
                "words": rel_words,
                "laughs": laughs,
                "smiles": [{"start": round(x0 - a, 2), "end": round(x1 - a, 2)} for x0, x1 in smiles],
                "laugh_count": len(laughs),
                "laugh_types": ",".join(sorted({lg["type"] for lg in laughs})),
                "laugh_peak": max((lg["peak"] for lg in laughs), default=0.0),
                "music": round(music, 3),
                "crowd": round(crowd, 3),
                "other_speech": 0.0,
            }
        )
    return rows
