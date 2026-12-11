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
    # a gap this long always ends a clip: at 1.0 s, a third of a 3 h interview's stretches made
    # clips under 2 s (dropped); at 1.5 s the median clip is ~5.5 s and ~15% more speech is kept
    break_s: float = 1.5
    overlap_margin_s: float = 0.1  # kept away from other speakers' turns
    # one speaker's turns this close are one stretch: the diarizer ends a turn at most pauses
    # (median turn 1.7 s, median gap 0.5 s in a 3 h interview), which made clips of 2-4 s
    join_gap_s: float = 1.5
    laugh_reach_s: float = 0.6  # a laugh starting this close to a clip's edge is taken in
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


def reach_laughs(
    pieces: list[dict], turns: list[dict], laughs_by_owner: dict[str, list[dict]], o: SplitOptions
) -> list[dict]:
    """Stretch pieces over their speaker's laughs at their edges. The diarizer often leaves
    laughter out of speech turns (it isn't speech), so a laugh right after a sentence fell
    outside its clip; it is taken in unless another speaker is talking there."""
    out = []
    for p in pieces:
        a, b = p["start"], p["end"]
        for lg in laughs_by_owner.get(p["speaker"], []):
            if p["end"] - o.laugh_reach_s <= lg["start"] <= p["end"] + o.laugh_reach_s and lg["end"] > b:
                b = max(b, lg["end"] + 0.1)
            if p["start"] - o.laugh_reach_s <= lg["end"] <= p["start"] + o.laugh_reach_s and lg["start"] < a:
                a = min(a, lg["start"] - 0.1)
        busy = [
            (t["start"] - o.overlap_margin_s, t["end"] + o.overlap_margin_s)
            for t in turns
            if t["speaker"] != p["speaker"] and t["end"] > a and t["start"] < b
        ]
        for x0, x1 in busy:  # never into someone else's turn
            if x1 <= p["start"] + 1e-6:
                a = max(a, x1)
            if x0 >= p["end"] - 1e-6:
                b = min(b, x0)
        out.append({**p, "start": min(a, p["start"]), "end": max(b, p["end"])})
    return out


def cut_at_pauses(
    words: list[dict], lo: float, hi: float, o: SplitOptions, laughs: list[dict] | None = None
) -> list[tuple[float, float, list[dict]]]:
    """Group a piece's words (absolute times) into clips: start at a word, end at the first pause
    after `target_s`, always at a long gap or before `max_s`. Bounds pad the words a little but
    stay inside [lo, hi], and take in the speaker's `laughs` at the clip's edges (without
    reaching into the next clip's words)."""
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
        floor = words[i - 1]["end"] if i else lo
        ceil = words[j + 1]["start"] if j + 1 < len(words) else hi
        a = max(lo, group[0]["start"] - 0.15, floor)
        b = min(hi, group[-1]["end"] + 0.25, ceil)
        for lg in laughs or []:
            if b - o.laugh_reach_s <= lg["start"] < ceil and lg["end"] > b:
                b = min(hi, ceil, max(b, lg["end"] + 0.1))
            if floor < lg["end"] <= a + o.laugh_reach_s and lg["start"] < a:
                a = max(lo, floor, min(a, lg["start"] - 0.1))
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
    mine = laughs_by_owner.get(piece["speaker"], [])
    for a, b, group in cut_at_pauses(words, piece["start"], piece["end"], o, mine):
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


@dataclass
class SplitPlan:
    """Everything a split decides before audio is cut: the clip rows (with words), the voices'
    turns, and the counts. Made the same way on this Mac and on a rented CPU machine."""

    rows: list[dict[str, Any]]
    turns: list[dict[str, Any]]
    stats: dict[str, int]
    voices: list[str]  # voice keys, most talk first


def stretch_key(p: dict[str, Any]) -> str:
    return f"{p['speaker']}@{p['start']:.2f}-{p['end']:.2f}"


def plan_split(
    raw: list[tuple[float, float, str]],
    y: np.ndarray,
    sr: int,
    probs: dict[str, np.ndarray],
    *,
    source_id: int,
    run_id: int,
    names: list[str],
    detect: dict[str, float],
    asr: Any,
    threads: int,
    report: Any,
    heard: dict[str, list[dict[str, Any]]] | None = None,
    on_heard: Any = None,
) -> SplitPlan:
    """Who speaks when (`raw`: start, end, diarizer label) and the frame scores -> clip rows.

    Voice 1 talks most; each voice gets `names[i]`. Solo stretches are transcribed in parallel
    (`threads` recognisers share one model) and cut at pauses. `heard` holds stretches already
    transcribed (by an earlier attempt); `on_heard(key, words)` is told of each new one.
    `detect` is the laugh detector's threshold, min_laugh and merge_gap."""
    from concurrent.futures import ThreadPoolExecutor

    from .detect import detect_laughs
    from .speakers import attribute_laughs

    heard = heard or {}
    talk: dict[str, float] = {}
    for a, b, lab in raw:
        talk[lab] = talk.get(lab, 0.0) + (b - a)
    order = sorted(talk, key=lambda k: -talk[k])
    keys = {lab: f"src{source_id}-voice{i}" for i, lab in enumerate(order, 1)}
    voice_name = {keys[lab]: names[i] if i < len(names) else keys[lab] for i, lab in enumerate(order)}
    turns = [{"start": a, "end": b, "speaker": keys[lab]} for a, b, lab in sorted(raw) if b - a > 0.05]
    o = SplitOptions(laugh_threshold=detect["threshold"])
    laughs = detect_laughs(probs["laugh"], detect["threshold"], detect["min_laugh"], detect["merge_gap"])
    attribute_laughs(laughs, turns)
    by_owner: dict[str, list[dict[str, Any]]] = {}
    for lg in laughs:
        by_owner.setdefault(lg.get("owner") or "", []).append(lg)
    pieces = reach_laughs(solo_pieces(turns, o.overlap_margin_s, o.join_gap_s), turns, by_owner, o)
    pieces = [p for p in pieces if p["end"] - p["start"] >= o.min_s]

    def transcribe(p: dict[str, Any]) -> list[dict[str, Any]]:
        done = heard.get(stretch_key(p))
        if done is not None:
            return done
        words = asr.words(y[int(p["start"] * sr) : int(p["end"] * sr)], sr)
        return [{**w, "start": w["start"] + p["start"], "end": w["end"] + p["start"]} for w in words]

    rows: list[dict[str, Any]] = []
    # Vosk decodes on one core per recogniser and releases the GIL: transcribe stretches in
    # parallel, sharing one model, and cut them in order
    with ThreadPoolExecutor(max_workers=max(1, threads)) as pool:
        for i, (p, words) in enumerate(zip(pieces, pool.map(transcribe, pieces), strict=True), 1):
            if on_heard is not None and stretch_key(p) not in heard:
                on_heard(stretch_key(p), words)
            if i == 1 or i % 5 == 0:
                report(
                    f"transcribing and cutting: {i} of {len(pieces)} stretches",
                    45 + round(45 * i / len(pieces)),
                )
            for r in clip_rows(p, words, probs, by_owner, o):
                confs = [w["probability"] for w in r["words"] if w.get("probability") is not None]
                r.update(
                    id=f"split{run_id}_{round(r['source_start'] * 100):08d}",
                    speaker_name=voice_name[r["speaker"]],
                    video_start=r["source_start"],
                    asr_engine=asr.name,
                    asr_confidence=round(sum(confs) / len(confs), 3) if confs else None,
                    owner_confidence=None,
                    owner_ambiguous=False,
                    hindi_prob=None,
                )
                rows.append(r)
    return SplitPlan(rows=rows, turns=turns, stats=o.stats, voices=[keys[lab] for lab in order])
