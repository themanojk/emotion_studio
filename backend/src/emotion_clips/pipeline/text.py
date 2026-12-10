"""Transcript text: Hindi checks, cleaning ASR output, inserting event tags.

tag_words / tag_detailed are written for laughter today (<laugh>, <laughing>...</laughing>);
they take the tag names as arguments so other event categories can reuse them.
"""

from __future__ import annotations

import re

LAUGH_TAG = "<laugh>"


LAUGH_WORD_RE = re.compile(
    r"^[\W_]*(?:(?:ha)+h?|(?:he){2,}h?|heh|hah|(?:हा)+|(?:ही){2,}|(?:हे){2,}|(?:हि){2,})[\W_]*$", re.IGNORECASE
)


def devanagari_ratio(text: str) -> float:
    letters = [c for c in text if c.isalpha() or "ऀ" <= c <= "ॿ"]
    if not letters:
        return 0.0
    return sum(1 for c in letters if "ऀ" <= c <= "ॿ") / len(letters)


def is_hindi(text: str, min_ratio: float = 0.6) -> bool:
    return devanagari_ratio(text) >= min_ratio


def _overlaps(word: dict, regions: list[dict], pad: float = 0.1) -> bool:
    return any(word["start"] < r["end"] + pad and word["end"] > r["start"] - pad for r in regions)


def clean_words(words: list[dict], regions: list[dict]) -> list[dict]:
    """Drop whisper's own laugh / non-speech annotations so they don't end up in the text."""
    out, depth = [], 0
    for w in words:
        t = w["word"]
        opens = t.count("(") + t.count("[")
        closes = t.count(")") + t.count("]")
        if depth > 0 or opens > 0 or t.startswith("*") or "♪" in t:
            depth = max(depth + opens - closes, 0)
            continue
        if LAUGH_WORD_RE.match(t) and _overlaps(w, regions):
            continue
        out.append(w)
    return out


def tag_words(words: list[dict], regions: list[dict], tag: str = LAUGH_TAG) -> str:
    """Insert `tag` before the first word that ends after each laugh starts
    (before the laughed-through word, or at the gap where the laugh sits)."""
    positions = set()
    for r in regions:
        idx = next((i for i, w in enumerate(words) if w["end"] > r["start"] + 0.02), len(words))
        positions.add(idx)
    parts = []
    for i, w in enumerate(words):
        if i in positions:
            parts.append(tag)
        parts.append(w["word"])
    if len(words) in positions:
        parts.append(tag)
    return " ".join(parts)


def _ov(w: dict, r: dict, m: float = 0.05) -> bool:
    return w["start"] < r["end"] - m and w["end"] > r["start"] + m


def tag_detailed(words: list[dict], regs: list[dict]) -> str:
    """<laughing> … </laughing> around words spoken while laughing, <laugh> for laughs between words."""
    gap_regs = [r for r in regs if not any(_ov(w, r) for w in words)]
    positions = {
        next((i for i, w in enumerate(words) if w["start"] >= r["start"]), len(words)) for r in gap_regs
    }
    parts, inside = [], False
    for i, w in enumerate(words):
        if i in positions:
            if inside:
                parts.append("</laughing>")
                inside = False
            parts.append("<laugh>")
        laughing = any(_ov(w, r) for r in regs)
        if laughing and not inside:
            parts.append("<laughing>")
            inside = True
        elif not laughing and inside:
            parts.append("</laughing>")
            inside = False
        parts.append(w["word"])
    if inside:
        parts.append("</laughing>")
    if len(words) in positions:
        parts.append("<laugh>")
    return " ".join(parts)


def shift(items: list[dict], by: float) -> list[dict]:
    return [{**it, "start": round(it["start"] - by, 2), "end": round(it["end"] - by, 2)} for it in items]
