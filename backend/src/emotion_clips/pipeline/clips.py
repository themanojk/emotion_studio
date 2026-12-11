"""Build: turn confirmed moments into single-speaker, transcribed, tagged clips."""

from __future__ import annotations

import csv
import json
import logging
import random
from pathlib import Path

import numpy as np

from .audio import hhmmss, load_audio, parse_time, resample, slug
from .detect import SED_FPS, detect_laughs, laughs_at
from .speakers import (
    EMB_SR,
    attribute_laughs,
    diarize_around,
    group_by_owner,
    other_speech,
    overlap,
    speaker_at,
)
from .text import _ov, clean_words, is_hindi, shift, tag_detailed, tag_words

logger = logging.getLogger(__name__)


CSV_FIELDS = [
    "id",
    "clip",
    "speaker",
    "speaker_name",
    "transcript",
    "tagged",
    "duration",
    "laugh_count",
    "laugh_types",
    "laugh_peak",
    "owner_confidence",
    "other_speech",
    "source_file",
    "source_start",
    "source_end",
]


def load_moments(args, files: list[Path]) -> dict[str, list[float]]:
    """--at / --moments -> {file name: [seconds]}."""
    marks: dict[str, list[float]] = {}
    if args.moments:
        data = json.loads(Path(args.moments).expanduser().read_text(encoding="utf-8"))
        items = data if isinstance(data, list) else [data]
        for it in items:
            name = Path(str(it.get("file", ""))).name
            marks.setdefault(name, []).extend(parse_time(str(t)) for t in it.get("laughs", []))
    if args.at:
        if len(files) != 1:
            raise SystemExit("--at needs a single audio file as --input (use --moments for several files)")
        marks.setdefault(files[0].name, []).extend(parse_time(t) for t in args.at.split(",") if t.strip())
    return marks


class Writer:
    def __init__(self, out: Path):
        self.out = out
        for sub in ("clips", "transcripts", "tagged", "diarization", "speakers"):
            (out / sub).mkdir(parents=True, exist_ok=True)
        self.jsonl_path, self.csv_path = out / "metadata.jsonl", out / "metadata.csv"
        self.progress_path = out / "progress.json"
        self.seen: set[str] = set()
        self.laugh_n = self.neutral_n = 0
        if self.jsonl_path.exists():
            for line in self.jsonl_path.read_text(encoding="utf-8").splitlines():
                try:
                    r = json.loads(line)
                except json.JSONDecodeError:
                    continue
                self.seen.add(r.get("id", ""))
                if r.get("laugh_count"):
                    self.laugh_n += 1
                else:
                    self.neutral_n += 1
        new_csv = not self.csv_path.exists() or self.csv_path.stat().st_size == 0
        self.csv_f = open(self.csv_path, "a", newline="", encoding="utf-8")
        self.csv_w = csv.DictWriter(self.csv_f, fieldnames=CSV_FIELDS, delimiter="|", extrasaction="ignore")
        if new_csv:
            self.csv_w.writeheader()
        self.jsonl_f = open(self.jsonl_path, "a", encoding="utf-8")
        self.progress = (
            json.loads(self.progress_path.read_text()) if self.progress_path.exists() else {"files": {}}
        )

    def is_done(self, key: str, stamp: str) -> bool:
        return self.progress["files"].get(key) == stamp

    def mark_done(self, key: str, stamp: str) -> None:
        self.progress["files"][key] = stamp
        self.progress_path.write_text(json.dumps(self.progress, indent=1))

    def write(self, rec: dict, audio: np.ndarray, sr: int) -> None:
        import soundfile as sf

        (self.out / "clips" / rec["speaker"]).mkdir(parents=True, exist_ok=True)
        rec["clip"] = f"clips/{rec['speaker']}/{rec['id']}.wav"
        sf.write(self.out / rec["clip"], audio, sr, subtype="PCM_16")
        (self.out / "transcripts" / f"{rec['id']}.txt").write_text(rec["transcript"] + "\n", encoding="utf-8")
        (self.out / "tagged" / f"{rec['id']}.txt").write_text(rec["tagged"] + "\n", encoding="utf-8")
        self.csv_w.writerow(rec)
        self.jsonl_f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        self.csv_f.flush()
        self.jsonl_f.flush()
        self.seen.add(rec["id"])
        if rec["laugh_count"]:
            self.laugh_n += 1
        else:
            self.neutral_n += 1

    def write_rttm(self, name: str, turns: list[dict]) -> None:
        lines = [
            f"SPEAKER {slug(name)} 1 {t['start']:.3f} {t['end'] - t['start']:.3f} <NA> <NA> {t['speaker']} <NA> <NA>"
            for t in turns
        ]
        (self.out / "diarization" / f"{slug(name)}.rttm").write_text("\n".join(lines) + "\n")

    def close(self) -> None:
        self.csv_f.close()
        self.jsonl_f.close()


def make_clip(y, sr, win_s, win_e, owner, laughs, turns, all_laughs, asr, args, stats) -> dict | None:
    """Transcribe [win_s, win_e], keep only the owner's own run of words around the laughs."""
    seg = y[int(win_s * sr) : int(win_e * sr)]
    wl = len(seg) / sr
    if args.language == "hi":
        p_hi = asr.hindi_prob(seg, sr)
        if p_hi is not None and p_hi < args.min_hindi_prob:
            stats["not_language"] += 1
            return None
    else:
        p_hi = None
    rel = shift(laughs, win_s)
    words = clean_words(asr.words(seg, sr), rel)
    if not asr.confident(args):
        stats["low_confidence"] += 1
        return None
    words = [dict(w) for w in words if w["start"] >= 0.05 and w["end"] <= wl - 0.05]
    others = [t for t in turns if t["speaker"] != owner]
    for w in words:
        a0, a1 = win_s + w["start"], win_s + w["end"]
        w["speaker"] = speaker_at(turns, a0, a1)
        # a word half-covered by someone else's speech is not clean single-speaker audio
        w["crossed"] = any(overlap(a0, a1, t["start"], t["end"]) > 0.5 * max(0.05, a1 - a0) for t in others)

    def mine(w):
        return w["speaker"] in (owner, None) and not w["crossed"]

    if rel:
        anchor = next((i for i, w in enumerate(words) if w["end"] > rel[0]["start"] + 0.02), len(words))
    else:
        anchor = len(words) // 2
    left = anchor
    while left > 0 and mine(words[left - 1]):
        left -= 1
    right = anchor
    while right < len(words) and mine(words[right]):
        right += 1
    own = words[left:right]
    if len(own) < args.min_words:
        stats["few_words"] += 1
        return None
    cs, ce = own[0]["start"] - 0.15, own[-1]["end"] + 0.3
    if rel:
        cs, ce = min(cs, rel[0]["start"] - 0.1), max(ce, rel[-1]["end"] + 0.15)
    prev_other = max((w["end"] for w in words[:left]), default=0.0)
    next_other = min((w["start"] for w in words[right:]), default=wl)
    cs, ce = max(0.0, cs, prev_other), min(wl, ce, next_other)
    for t in others:  # never start or end inside someone else's turn
        if t["start"] < win_s + cs < t["end"]:
            cs = t["end"] - win_s
        if t["start"] < win_s + ce < t["end"]:
            ce = t["start"] - win_s
    if not (1.5 <= ce - cs <= args.max_len):
        stats["bad_length"] += 1
        return None
    a0, a1 = win_s + cs, win_s + ce
    other = other_speech(turns, owner, a0, a1)
    if other > args.max_overlap:
        stats["overlap"] += 1
        return None
    others_laughing = [
        l for l in all_laughs if l.get("owner") != owner and overlap(a0, a1, l["start"], l["end"]) > 0.15
    ]
    if others_laughs_block(others_laughing, args):
        stats["other_laugh"] += 1
        return None
    transcript = " ".join(w["word"] for w in own)
    if args.language == "hi" and not is_hindi(transcript):
        stats["not_language"] += 1
        return None
    own_c = [{k: w.get(k) for k in ("start", "end", "word", "probability")} for w in shift(own, cs)]
    regs = []
    for r in shift(rel, cs):
        rr = {
            "start": r["start"],
            "end": r["end"],
            "peak": r["peak"],
            "marked_at": r.get("marked_at"),
            "owner_confidence": r.get("owner_confidence"),
            "ambiguous": r.get("ambiguous", False),
            "source": r.get("source", "audio"),
        }
        rr["type"] = "speech_laugh" if any(_ov(w, rr) for w in own_c) else "laugh"
        regs.append(rr)
    return {
        "audio": seg[int(cs * sr) : int(ce * sr)],
        "abs_start": a0,
        "abs_end": a1,
        "words": own_c,
        "laughs": regs,
        "transcript": transcript,
        "tagged": tag_words(own_c, regs) if regs else transcript,
        "tagged_detailed": tag_detailed(own_c, regs) if regs else transcript,
        "other_speech": round(other, 3),
        "hindi_prob": None if p_hi is None else round(p_hi, 3),
        "asr_confidence": asr.confidence(),
        "asr_engine": getattr(asr, "name", None),
    }


def others_laughs_block(others: list[dict], args) -> bool:
    return bool(others) and not args.keep_mixed


def process_file(
    path: Path,
    rel_name: str,
    ctx: dict,
    args,
    writer: Writer,
    stats_total: dict,
    marked: list[float] | None = None,
) -> dict:
    stats = {
        k: 0
        for k in (
            "laughs",
            "owned",
            "ambiguous",
            "groups",
            "noisy",
            "not_language",
            "low_confidence",
            "few_words",
            "bad_length",
            "overlap",
            "other_laugh",
            "kept",
            "neutral",
            "errors",
        )
    }
    logger.info(f"step: laughter {rel_name}")
    y, sr = load_audio(path)
    total = len(y) / sr
    probs = ctx["detector"].frame_probs(y, sr)
    if marked:
        laughs = laughs_at(probs["laugh"], marked, total)
    else:
        laughs = detect_laughs(probs["laugh"], args.threshold, args.min_laugh, args.merge_gap)
    stats["laughs"] = len(laughs)
    lp = probs["laugh"]
    stats["peak_laugh"] = round(float(lp.max()), 3) if lp.size else 0.0
    stats["seconds_over_0.1"] = round(float((lp >= 0.1).sum()) / SED_FPS, 1)
    stats["minutes"] = round(total / 60, 1)
    if not laughs and not args.diarize_all:
        return stats

    # ---- who speaks when, and who is who
    y16 = resample(y, sr, EMB_SR)
    saved = getattr(args, "saved_turns", None)
    if saved and Path(saved).is_file():  # the recording was analysed: who speaks is known already
        logger.info("step: diarization: using the saved analysis")
        raw = [(float(a), float(b), f"W1_{lab}") for a, b, lab in json.loads(Path(saved).read_text())]
    else:
        raw = diarize_around(y16, total, laughs, ctx, args)
    local: dict[str, list[tuple[float, float]]] = {}
    for a, b, lab in raw:
        if b - a > 0.05:
            local.setdefault(lab, []).append((a, b))
    mapping: dict[str, str] = {}
    logger.info(f"step: voices ({len(local)} speaker(s) found)")
    for lab, spans in local.items():
        spans = sorted(spans, key=lambda s: s[1] - s[0], reverse=True)
        pieces, secs = [], 0.0
        for a, b in spans:
            if b - a < 0.4:
                continue
            pieces.append(y16[int(a * EMB_SR) : int(b * EMB_SR)])
            secs += b - a
            if secs >= 30:
                break
        if secs < 1.0:
            mapping[lab] = "unknown"
            continue
        sample = np.concatenate(pieces)
        sid, sim = ctx["registry"].assign(ctx["embedder"].embed(sample), secs, rel_name)
        mapping[lab] = sid
        ref = writer.out / "speakers" / sid / "reference.wav"
        if not ref.exists():
            import soundfile as sf

            ref.parent.mkdir(parents=True, exist_ok=True)
            sf.write(ref, sample[: EMB_SR * 10], EMB_SR, subtype="PCM_16")
        logger.debug(f"{rel_name}: {lab} -> {sid} (similarity {sim:.2f}, {secs:.0f}s of speech)")
    turns = sorted(
        ({"start": a, "end": b, "speaker": mapping.get(lab, "unknown")} for a, b, lab in raw if b - a > 0.05),
        key=lambda t: t["start"],
    )
    turns = [t for t in turns if t["speaker"] != "unknown"]
    writer.write_rttm(rel_name, turns)

    attribute_laughs(laughs, turns)
    for lg in laughs:  # a laugh you marked is never dropped for lack of an owner: nearest turn
        if marked and not lg.get("owner") and turns:
            near = min(turns, key=lambda t: min(abs(t["start"] - lg["start"]), abs(t["end"] - lg["end"])))
            lg["owner"], lg["owner_confidence"] = near["speaker"], 0.3
    stats["owned"] = sum(1 for l in laughs if l.get("owner"))
    stats["ambiguous"] = sum(1 for l in laughs if l.get("ambiguous"))
    asr = ctx["get_asr"]()
    reg = ctx["registry"]
    file_stem = slug(Path(rel_name).with_suffix("").as_posix())
    prev_end: dict[str, float] = {}
    laughing_speakers = set()
    kept_spans: list[tuple[float, float]] = []

    groups = group_by_owner(laughs, args.group_gap)
    for gi, group in enumerate(groups, 1):
        logger.info(f"step: clip {gi}/{len(groups)} at {hhmmss(group[0]['start'])}")
        stats["groups"] += 1
        owner = group[0]["owner"]
        g0, g1 = group[0]["start"], group[-1]["end"]
        if g1 - g0 > args.max_len:
            stats["bad_length"] += 1
            continue
        win_s = max(0.0, prev_end.get(owner, 0.0), g0 - args.ctx_before)
        win_e = min(total, g1 + args.ctx_after)
        if g0 < win_s:
            stats["bad_length"] += 1
            continue
        f0, f1 = int(win_s * SED_FPS), int(win_e * SED_FPS)
        music = float(probs["music"][f0:f1].mean()) if f1 > f0 else 1.0
        crowd = float(probs["crowd"][f0:f1].mean()) if f1 > f0 else 1.0
        if (music > args.max_music or crowd > args.max_crowd) and not marked:
            stats["noisy"] += 1
            continue
        before = dict(stats)
        try:
            clip = make_clip(y, sr, win_s, win_e, owner, group, turns, laughs, asr, args, stats)
        except Exception as e:
            stats["errors"] += 1
            logger.error(f"error at {hhmmss(g0)}: {e}", exc_info=logger.isEnabledFor(logging.DEBUG))
            continue
        if clip is None:
            why = next((k for k in stats if stats[k] != before.get(k)), "unknown")
            logger.log(
                logging.INFO if marked else logging.DEBUG,
                f"{hhmmss(g0)} ({owner}): skipped - {REASONS.get(why, why)}",
            )
            continue
        cid = f"{file_stem}_{int(clip['abs_start'] * 100):08d}"
        if cid in writer.seen:
            logger.info(f"{hhmmss(g0)}: already in the dataset as {cid}")
            continue
        rec = _record(cid, owner, reg, clip, rel_name, music, crowd)
        writer.write(rec, clip["audio"], sr)
        reg.count_clip(owner, rec["duration"], True)
        prev_end[owner] = clip["abs_end"]
        kept_spans.append((clip["abs_start"], clip["abs_end"]))
        laughing_speakers.add(owner)
        stats["kept"] += 1
        if logger.isEnabledFor(logging.DEBUG):
            where = (
                f" (marked {', '.join(hhmmss(l['marked_at']) for l in group if 'marked_at' in l)})"
                if marked
                else ""
            )
            logger.debug(f"[{owner}] {cid}{where}: {clip['tagged']}")

    # ---- neutral clips of the same voices, for balance
    if args.neutral_ratio > 0 and laughing_speakers and not marked:
        cands = [
            t for t in turns if t["speaker"] in laughing_speakers and 3.0 <= t["end"] - t["start"] <= 12.0
        ]
        random.shuffle(cands)
        for t in cands:
            if writer.neutral_n >= args.neutral_ratio * writer.laugh_n:
                break
            f0, f1 = int(t["start"] * SED_FPS), int(t["end"] * SED_FPS)
            if f1 <= f0 or probs["laugh"][f0:f1].max() >= min(args.assist_threshold, 0.5 * args.threshold):
                continue
            if any(overlap(t["start"] - 1.0, t["end"] + 1.0, l["start"], l["end"]) > 0 for l in laughs):
                continue  # no laugh anywhere near a neutral clip
            if any(overlap(t["start"], t["end"], a, b) > 0 for a, b in kept_spans):
                continue  # never re-use audio that is already in a clip
            music = float(probs["music"][f0:f1].mean())
            crowd = float(probs["crowd"][f0:f1].mean())
            if music > args.max_music or crowd > args.max_crowd:
                continue
            try:
                clip = make_clip(
                    y, sr, t["start"], t["end"], t["speaker"], [], turns, laughs, asr, args, stats
                )
            except Exception:
                stats["errors"] += 1
                continue
            if clip is None:
                continue
            cid = f"{file_stem}_{int(clip['abs_start'] * 100):08d}"
            if cid in writer.seen:
                continue
            rec = _record(cid, t["speaker"], reg, clip, rel_name, music, crowd)
            writer.write(rec, clip["audio"], sr)
            reg.count_clip(t["speaker"], rec["duration"], False)
            kept_spans.append((clip["abs_start"], clip["abs_end"]))
            stats["neutral"] += 1
    reg.save()
    return stats


REASONS = {
    "low_confidence": "Vosk wasn't confident in the words (try --min-word-conf 0.4)",
    "few_words": "fewer than --min-words words of this speaker around the laugh",
    "bad_length": "clip would be shorter than 1.5 s or longer than --max-len",
    "overlap": "another speaker talks over it (raise --max-overlap)",
    "other_laugh": "someone else laughs in the same stretch (--keep-mixed keeps it)",
    "not_language": "doesn't look like Hindi",
}


def _record(cid, owner, reg, clip, rel_name, music, crowd) -> dict:
    laughs = clip["laughs"]
    return {
        "id": cid,
        "speaker": owner,
        "speaker_name": reg.name(owner) or "",
        "transcript": clip["transcript"],
        "tagged": clip["tagged"],
        "tagged_detailed": clip["tagged_detailed"],
        "duration": round(clip["abs_end"] - clip["abs_start"], 2),
        "laugh_count": len(laughs),
        "laugh_types": ",".join(sorted({l["type"] for l in laughs})),
        "laugh_peak": max((l["peak"] for l in laughs), default=0.0),
        "owner_confidence": min((l["owner_confidence"] or 0 for l in laughs), default=None)
        if laughs
        else None,
        "owner_ambiguous": any(l.get("ambiguous") for l in laughs),
        "other_speech": clip["other_speech"],
        "music": round(music, 3),
        "crowd": round(crowd, 3),
        "hindi_prob": clip["hindi_prob"],
        "asr_confidence": clip["asr_confidence"],
        "asr_engine": clip.get("asr_engine"),
        "source_file": rel_name,
        "source_start": round(clip["abs_start"], 2),
        "source_end": round(clip["abs_end"], 2),
        "video_start": round(clip["abs_start"], 2),
        "laughs": laughs,
        "words": clip["words"],
    }
