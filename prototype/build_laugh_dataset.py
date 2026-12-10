#!/usr/bin/env python3
"""
Build a Hindi "talking while laughing" TTS dataset from YODAS2 (CC BY 3.0).

Source: https://huggingface.co/datasets/espnet/yodas2 — YouTube videos released
under Creative Commons, with captions. Only the Hindi subsets are used:
  hi000  (default, 182 shards)   hi100 (7 shards)
Every other language is refused.

Pipeline (per shard):
  1. Download data/<subset>/audio/<n>.tar.gz (full videos, 24 kHz) and
     data/<subset>/text/<n>.json (caption lines with start/end times).
  2. Run a PANNs sound-event detector over each whole video: per-frame
     probabilities for laughter, music and crowd noise.
  3. Find laughs: frames above --threshold, plus weaker laughs (above
     --assist-threshold) where the uploader's captions mark a laugh,
     e.g. (हंसी), [Laughing], हा हा.
  4. Cut a clip around each laugh (a few seconds of speech before and after),
     skip it if the surrounding captions aren't Hindi or it's drowned in music /
     crowd noise, transcribe it with faster-whisper (Hindi, word timestamps),
     trim to whole words, and insert <laugh> where each laugh starts.
  5. Add some neutral (no-laugh) clips: --negative-ratio per laughing clip.

Output (default data/laugh-dataset/):
  clips/<id>.wav          audio clip (24 kHz mono)
  transcripts/<id>.txt    plain Hindi transcription
  tagged/<id>.txt         transcription with <laugh> tags
  metadata.csv            id|clip|transcript|tagged|duration|laugh_count|laugh_peak|music|video_id|shard
  metadata.jsonl          same + laugh regions, word timings, captions, position in the video,
                          laugh_source (audio / caption+audio), audience_hint
  progress.json           shards already processed (the script resumes from here)

Attribution: YODAS (Li et al., 2024) and the CC BY YouTube creators - keep it when you ship.

Examples:
  python scripts/build_laugh_dataset.py --num-shards 2 -v
  python scripts/build_laugh_dataset.py --shards-file data/laugh-scan/top_shards.txt --num-shards 10 --delete-tars
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import random
import re
import tarfile
import tempfile
import time
import urllib.request
from pathlib import Path

import numpy as np

REPO_ID = "espnet/yodas2"
HINDI_SUBSETS = ("hi000", "hi100")
LANGUAGE = "hi"
AUDIO_EXTS = (".wav", ".flac", ".mp3", ".m4a", ".ogg", ".opus", ".webm")

PANNS_DIR = Path.home() / "panns_data"
PANNS_LABELS_URL = "http://storage.googleapis.com/us_audioset/youtube_corpus/v1/csv/class_labels_indices.csv"
PANNS_CKPT_URL = "https://zenodo.org/record/3987831/files/Cnn14_DecisionLevelMax_mAP%3D0.385.pth?download=1"
LAUGH_LABELS = {"Laughter", "Giggle", "Snicker", "Belly laugh", "Chuckle, chortle"}
MUSIC_LABELS = {"Music"}
CROWD_LABELS = {"Crowd", "Applause", "Cheering"}

SED_SR = 32000   # PANNs input rate
SED_HOP = 320    # -> 100 frames per second
SED_FPS = SED_SR // SED_HOP
SED_CHUNK_S = 60 # analyse long videos in 60 s pieces
ASR_SR = 16000

LAUGH_TAG = "<laugh>"
CSV_FIELDS = ["id", "clip", "transcript", "tagged", "duration", "laugh_count",
              "laugh_peak", "music", "video_id", "shard"]

# Whisper sometimes writes the laugh itself as text: "(हंसी)", "हाहा", "haha".
LAUGH_WORD_RE = re.compile(
    r"^[\W_]*(?:(?:ha)+h?|(?:he){2,}h?|heh|hah|(?:हा)+|(?:ही){2,}|(?:हे){2,}|(?:हि){2,})[\W_]*$",
    re.IGNORECASE)

# Laugh markers that uploaders put in captions.
_BRACKET = r"[\[\(\*（【][^\]\)\*）】]{0,60}[\]\)\*）】]"
_LAUGH_STEMS = r"(?:हँस|हंस|हस|हसी|ठहाक|मुस्कुरा|मुस्करा|laugh|giggl|chuckl|smil|lol)"
TAGGED_RE = re.compile(r"[\[\(\*（【][^\]\)\*）】]{0,40}" + _LAUGH_STEMS + r"[^\]\)\*）】]{0,40}[\]\)\*）】]", re.I)
HAHA_RE = re.compile(r"(?:^|[\s,!.।?])(?:(?:हा|हाँ|हे|ही)[\s,!.।]*){2,}(?=$|[\s,!.।?])"
                     r"|\b(?:ha[\s,!.]*){2,}\b|\b(?:he){2,}h?\b", re.I)
EMOJI_RE = re.compile("[\U0001F602\U0001F923\U0001F606\U0001F604\U0001F601\U0001F639]")
BRACKET_RE = re.compile(_BRACKET)
AUDIENCE_RE = re.compile(r"ताली|तालियाँ|तालियां|applause|audience|crowd", re.I)


# --------------------------------------------------------------------------- utils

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


def decode_audio(data: bytes, ext: str) -> tuple[np.ndarray, int]:
    """Decode audio bytes to mono float32 (soundfile first, librosa/ffmpeg as fallback)."""
    try:
        import soundfile as sf
        y, sr = sf.read(io.BytesIO(data), dtype="float32", always_2d=False)
    except Exception:
        import librosa
        with tempfile.NamedTemporaryFile(suffix=ext or ".bin", delete=False) as f:
            f.write(data)
            tmp_name = f.name
        try:
            y, sr = librosa.load(tmp_name, sr=None, mono=True)
        finally:
            os.unlink(tmp_name)
    y = np.asarray(y, dtype=np.float32)
    if y.ndim > 1:
        y = y.mean(axis=1)
    return y, int(sr)


def devanagari_ratio(text: str) -> float:
    letters = [c for c in text if c.isalpha() or "ऀ" <= c <= "ॿ"]
    if not letters:
        return 0.0
    return sum(1 for c in letters if "ऀ" <= c <= "ॿ") / len(letters)


def is_hindi(text: str, min_ratio: float = 0.6) -> bool:
    return devanagari_ratio(text) >= min_ratio


def classify_marker(text: str) -> str | None:
    """'tag' for (हंसी)/[Laughing], 'haha' for हा हा / haha, 'emoji' for 😂, else None."""
    if TAGGED_RE.search(text):
        return "tag"
    if HAHA_RE.search(text):
        return "haha"
    if EMOJI_RE.search(text):
        return "emoji"
    return None


def strip_markers(text: str) -> str:
    """Caption text without bracketed notes and emoji, for language checks."""
    return EMOJI_RE.sub(" ", BRACKET_RE.sub(" ", text)).strip()


def has_letters(text: str) -> bool:
    return any(c.isalpha() or "ऀ" <= c <= "ॿ" for c in text)


# ---------------------------------------------------------------- YODAS2 reading

def load_captions(path: Path) -> dict[str, list[dict]]:
    """text/<n>.json -> {video_id: [{start, end, text}, ...]} (seconds)."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, dict):
        data = [{"audio_id": k, "text": v} for k, v in data.items()]
    out: dict[str, list[dict]] = {}
    for obj in data:
        vid = str(obj.get("audio_id", ""))
        utts = []
        for key, text in (obj.get("text") or {}).items():
            fields = str(key).split("-")
            try:
                start, end = float(fields[-2]) / 100, float(fields[-1]) / 100
            except (IndexError, ValueError):
                continue
            text = str(text).strip()
            if end > start and text:
                utts.append({"start": start, "end": end, "text": text})
        if vid and utts:
            out[vid] = sorted(utts, key=lambda u: u["start"])
    return out


def iter_videos(tar_path: Path):
    """Yield (video_id, audio_bytes, ext) from an audio/<n>.tar.gz shard."""
    with tarfile.open(tar_path, "r|*") as tf:
        for member in tf:
            if not member.isfile():
                continue
            name = os.path.basename(member.name)
            stem, ext = os.path.splitext(name)
            if ext.lower() not in AUDIO_EXTS:
                continue
            fh = tf.extractfile(member)
            if fh is not None:
                yield stem, fh.read(), ext.lower()


def captions_between(utts: list[dict], t0: float, t1: float) -> str:
    return " ".join(u["text"] for u in utts if u["end"] > t0 and u["start"] < t1)


def hindi_context(utts: list[dict], t0: float, t1: float) -> bool:
    """True if the captions overlapping [t0, t1] are Hindi (laugh-only lines are ignored)."""
    text = strip_markers(captions_between(utts, t0, t1))
    return has_letters(text) and is_hindi(text)


def build_clips(utts: list[dict], total: float, min_len: float, max_len: float,
                max_gap: float, pad: float) -> list[dict]:
    """Group consecutive Hindi caption lines into clips (used for neutral examples).
    Lines that are only a laugh/sound note, e.g. (Laughing), don't break a clip."""
    clips, cur = [], []

    def flush():
        if cur:
            s, e = cur[0]["start"], cur[-1]["end"]
            if min_len <= e - s <= max_len:
                clips.append({"start": round(max(0.0, s - pad), 2),
                              "end": round(min(total, e + pad), 2),
                              "caption": " ".join(u["text"] for u in cur)})
        cur.clear()

    for u in utts:
        clean = strip_markers(u["text"])
        speech_line = has_letters(clean)
        if (speech_line and not is_hindi(clean)) or u["end"] > total + 0.5:
            flush()
            continue
        if cur and (u["start"] - cur[-1]["end"] > max_gap or u["end"] - cur[0]["start"] > max_len):
            flush()
        cur.append(u)
    flush()
    return clips


# --------------------------------------------------------------- sound detection

def find_laugh_regions(prob: np.ndarray, threshold: float, min_dur: float,
                       merge_gap: float, fps: int = SED_FPS) -> list[dict]:
    """Per-frame laughter probability -> [{start, end, peak}] in seconds."""
    if prob.size == 0:
        return []
    from scipy.ndimage import median_filter
    smooth = median_filter(prob, size=9, mode="nearest")
    on = smooth >= threshold

    regions: list[list[int]] = []
    start = None
    for i, v in enumerate(on):
        if v and start is None:
            start = i
        elif not v and start is not None:
            regions.append([start, i])
            start = None
    if start is not None:
        regions.append([start, len(on)])

    merged: list[list[int]] = []
    for s, e in regions:
        if merged and (s - merged[-1][1]) / fps <= merge_gap:
            merged[-1][1] = e
        else:
            merged.append([s, e])

    return [{"start": round(s / fps, 2), "end": round(e / fps, 2),
             "peak": round(float(prob[s:e].max()), 3)}
            for s, e in merged if (e - s) / fps >= min_dur]


def video_laughs(probs: dict, utts: list[dict], args) -> list[dict]:
    """All laughs in a video: strong audio laughs + weaker ones confirmed by a caption marker."""
    laugh = probs["laugh"]
    found = [dict(r, source="audio", audience=False)
             for r in find_laugh_regions(laugh, args.threshold, args.min_laugh, args.merge_gap)]
    for u in utts:
        if classify_marker(u["text"]) not in ("tag", "haha"):
            continue
        f0 = int(max(0.0, u["start"] - 1.0) * SED_FPS)
        f1 = int((u["end"] + 1.0) * SED_FPS)
        for r in find_laugh_regions(laugh[f0:f1], args.assist_threshold, args.min_laugh, args.merge_gap):
            found.append({"start": round(r["start"] + f0 / SED_FPS, 2), "end": round(r["end"] + f0 / SED_FPS, 2),
                          "peak": r["peak"], "source": "caption+audio",
                          "audience": bool(AUDIENCE_RE.search(u["text"]))})
    found.sort(key=lambda r: r["start"])
    merged: list[dict] = []
    for r in found:
        if merged and r["start"] <= merged[-1]["end"] + args.merge_gap:
            m = merged[-1]
            m["end"] = max(m["end"], r["end"])
            m["peak"] = max(m["peak"], r["peak"])
            if r["source"] != "audio":
                m["source"] = "caption+audio"
            m["audience"] = m["audience"] or r["audience"]
        else:
            merged.append(dict(r))
    return merged


def group_laughs(laughs: list[dict], gap: float) -> list[list[dict]]:
    groups: list[list[dict]] = []
    for r in laughs:
        if groups and r["start"] - groups[-1][-1]["end"] <= gap:
            groups[-1].append(r)
        else:
            groups.append([r])
    return groups


class SoundDetector:
    def __init__(self, device: str):
        PANNS_DIR.mkdir(parents=True, exist_ok=True)
        # panns_inference fetches these with `wget`, which macOS doesn't ship; fetch them ourselves.
        fetch(PANNS_LABELS_URL, PANNS_DIR / "class_labels_indices.csv")
        ckpt = PANNS_DIR / "Cnn14_DecisionLevelMax.pth"
        fetch(PANNS_CKPT_URL, ckpt, min_bytes=int(3e8))
        from panns_inference import SoundEventDetection
        from panns_inference.config import labels
        self.sed = SoundEventDetection(checkpoint_path=str(ckpt), device=device)
        self.laugh = [i for i, lb in enumerate(labels) if lb in LAUGH_LABELS]
        self.music = [i for i, lb in enumerate(labels) if lb in MUSIC_LABELS]
        self.crowd = [i for i, lb in enumerate(labels) if lb in CROWD_LABELS]
        if not (self.laugh and self.music and self.crowd):
            raise RuntimeError("Expected AudioSet classes not found in the label file")

    def frame_probs(self, y: np.ndarray, sr: int) -> dict[str, np.ndarray]:
        y32 = resample(y, sr, SED_SR)
        step = SED_CHUNK_S * SED_SR
        parts = []
        for i in range(0, len(y32), step):
            seg = y32[i:i + step]
            n_frames = max(1, len(seg) // SED_HOP)
            if len(seg) < SED_SR:                      # model needs ~1 s minimum
                seg = np.pad(seg, (0, SED_SR - len(seg)))
            parts.append(self.sed.inference(seg[None, :])[0][:n_frames])
        fw = np.concatenate(parts) if parts else np.zeros((0, 527), dtype=np.float32)
        return {"laugh": fw[:, self.laugh].max(axis=1),
                "music": fw[:, self.music].max(axis=1),
                "crowd": fw[:, self.crowd].max(axis=1)}


# ------------------------------------------------------------------- transcription

class Transcriber:
    def __init__(self, model_name: str, device: str):
        from faster_whisper import WhisperModel
        compute_type = "float16" if device == "cuda" else "int8"
        log(f"Loading faster-whisper '{model_name}' on {device} ({compute_type})")
        self.model = WhisperModel(model_name, device=device, compute_type=compute_type)
        self.last_logprob = 0.0

    def hindi_prob(self, y: np.ndarray, sr: int) -> float | None:
        """Probability that the speech is Hindi (Hindi + Urdu, which Whisper confuses), or None."""
        if not hasattr(self.model, "detect_language"):
            return None
        try:
            lang, prob, all_probs = self.model.detect_language(resample(y, sr, ASR_SR))
        except Exception:
            return None
        probs = dict(all_probs) if all_probs else {lang: prob}
        return float(probs.get("hi", 0.0) + probs.get("ur", 0.0))

    def words(self, y: np.ndarray, sr: int) -> list[dict]:
        segments, _ = self.model.transcribe(
            resample(y, sr, ASR_SR), language=LANGUAGE, word_timestamps=True,
            beam_size=5, condition_on_previous_text=False,
        )
        out, lp, dur = [], 0.0, 0.0
        for seg in segments:
            d = max(0.01, float(seg.end - seg.start))
            lp += float(seg.avg_logprob) * d
            dur += d
            for w in seg.words or []:
                text = w.word.strip()
                if text:
                    out.append({"start": round(float(w.start), 2),
                                "end": round(float(w.end), 2), "word": text})
        self.last_logprob = lp / dur if dur else -9.0
        return out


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


def shift(items: list[dict], by: float) -> list[dict]:
    return [{**it, "start": round(it["start"] - by, 2), "end": round(it["end"] - by, 2)} for it in items]


# ------------------------------------------------------------------------ dataset IO

class DatasetWriter:
    def __init__(self, out: Path):
        self.out = out
        for sub in ("clips", "transcripts", "tagged"):
            (out / sub).mkdir(parents=True, exist_ok=True)
        self.csv_path = out / "metadata.csv"
        self.jsonl_path = out / "metadata.jsonl"
        self.progress_path = out / "progress.json"
        self.seen: set[str] = set()
        self.laugh_n = self.neutral_n = 0
        if self.jsonl_path.exists():
            with open(self.jsonl_path, encoding="utf-8") as f:
                for line in f:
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
        self.csv_w = csv.DictWriter(self.csv_f, fieldnames=CSV_FIELDS, delimiter="|",
                                    extrasaction="ignore")
        if new_csv:
            self.csv_w.writeheader()
        self.jsonl_f = open(self.jsonl_path, "a", encoding="utf-8")

    def done_shards(self) -> set[str]:
        if self.progress_path.exists():
            return set(json.loads(self.progress_path.read_text()).get("done_shards", []))
        return set()

    def mark_done(self, shard: str) -> None:
        done = sorted(self.done_shards() | {shard})
        self.progress_path.write_text(json.dumps({"done_shards": done}, indent=2))

    def write(self, clip_id: str, y: np.ndarray, sr: int, transcript: str, tagged: str,
              regions: list[dict], words: list[dict], extra: dict, shard: str) -> None:
        import soundfile as sf
        clip_rel = f"clips/{clip_id}.wav"
        sf.write(self.out / clip_rel, y, sr, subtype="PCM_16")
        (self.out / "transcripts" / f"{clip_id}.txt").write_text(transcript + "\n", encoding="utf-8")
        (self.out / "tagged" / f"{clip_id}.txt").write_text(tagged + "\n", encoding="utf-8")
        row = {
            "id": clip_id, "clip": clip_rel, "transcript": transcript, "tagged": tagged,
            "duration": round(len(y) / sr, 2), "laugh_count": len(regions),
            "laugh_peak": max((r["peak"] for r in regions), default=0.0),
            "music": extra.get("music", ""), "video_id": extra.get("video_id", ""), "shard": shard,
        }
        self.csv_w.writerow(row)
        self.jsonl_f.write(json.dumps({**extra, **row, "laughs": regions, "words": words,
                                       "sample_rate": sr, "language": LANGUAGE},
                                      ensure_ascii=False) + "\n")
        self.csv_f.flush()
        self.jsonl_f.flush()
        self.seen.add(clip_id)
        if regions:
            self.laugh_n += 1
        else:
            self.neutral_n += 1

    def close(self) -> None:
        self.csv_f.close()
        self.jsonl_f.close()


# --------------------------------------------------------------------- HF download

def hf_token(args) -> str | None:
    return args.hf_token or os.environ.get("HF_TOKEN") or None


def list_shards(subset: str, token: str | None) -> list[str]:
    """Shard numbers (e.g. '00000012') available for a Hindi subset."""
    from huggingface_hub import HfApi
    prefix = f"data/{subset}/audio/"
    log(f"Listing {REPO_ID}/{prefix} ...")
    files = HfApi(token=token).list_repo_files(REPO_ID, repo_type="dataset")
    shards = sorted(Path(f).name[:-len(".tar.gz")] for f in files
                    if f.startswith(prefix) and f.endswith(".tar.gz"))
    if not shards:
        raise SystemExit(f"No shards found under {prefix}")
    return shards


def shard_paths(subset: str, n: str) -> tuple[str, str]:
    if subset not in HINDI_SUBSETS:
        raise SystemExit(f"Refusing {subset}: only Hindi subsets {HINDI_SUBSETS} are allowed")
    return f"data/{subset}/audio/{n}.tar.gz", f"data/{subset}/text/{n}.json"


def download_shard(subset: str, n: str, cache_dir: Path, token: str | None) -> tuple[Path, Path]:
    from huggingface_hub import hf_hub_download
    out = []
    for rel in shard_paths(subset, n):
        local = cache_dir / rel
        if not local.exists():
            log(f"Downloading {rel} ...")
            local = Path(hf_hub_download(REPO_ID, filename=rel, repo_type="dataset",
                                         local_dir=str(cache_dir), token=token))
        out.append(local)
    return out[0], out[1]


# ------------------------------------------------------------------------- main loop

def make_clip(y, sr, win_s: float, win_e: float, laughs: list[dict], asr, args, stats) -> dict | None:
    """Transcribe the window, trim to whole words, return clip fields (times relative to the clip)."""
    seg = y[int(win_s * sr):int(win_e * sr)]
    win_len = len(seg) / sr
    rel_laughs = shift(laughs, win_s)
    p_hi = asr.hindi_prob(seg, sr)
    if p_hi is not None and p_hi < args.min_hindi_prob:
        stats["not_hindi"] += 1
        return None
    words = clean_words(asr.words(seg, sr), rel_laughs)
    logprob = getattr(asr, "last_logprob", 0.0)
    if logprob < args.min_logprob:
        stats["low_confidence"] += 1
        return None
    # words touching the window edges are probably cut in half
    words = [w for w in words if w["start"] >= 0.05 and w["end"] <= win_len - 0.05]
    if len(words) < args.min_words:
        stats["few_words"] += 1
        return None
    cs, ce = words[0]["start"] - 0.15, words[-1]["end"] + 0.3
    if rel_laughs:
        cs, ce = min(cs, rel_laughs[0]["start"] - 0.1), max(ce, rel_laughs[-1]["end"] + 0.15)
    cs, ce = max(0.0, cs), min(win_len, ce)
    if ce - cs > args.max_len or ce - cs < 1.5:
        stats["bad_length"] += 1
        return None
    transcript = " ".join(w["word"] for w in words)
    if not is_hindi(transcript):
        stats["not_hindi"] += 1
        return None
    words, regs = shift(words, cs), shift(rel_laughs, cs)
    return {"audio": seg[int(cs * sr):int(ce * sr)], "abs_start": win_s + cs, "abs_end": win_s + ce,
            "words": words, "laughs": regs, "transcript": transcript,
            "hindi_prob": None if p_hi is None else round(p_hi, 3), "asr_logprob": round(logprob, 3),
            "tagged": tag_words(words, regs) if regs else transcript}


def process_shard(audio_tar: Path, text_json: Path, shard: str, args, writer: DatasetWriter,
                  detector: SoundDetector, get_asr) -> dict:
    stats = {"videos": 0, "laughs": 0, "caption_assisted": 0, "groups": 0, "noisy": 0,
             "not_hindi": 0, "low_confidence": 0, "few_words": 0, "bad_length": 0, "kept": 0, "neutral": 0, "errors": 0}
    captions = load_captions(text_json)
    for vid, audio, ext in iter_videos(audio_tar):
        if args.max_clips and len(writer.seen) >= args.max_clips:
            break
        utts = captions.get(vid)
        if not utts:
            continue
        stats["videos"] += 1
        try:
            y, sr = decode_audio(audio, ext)
            total = len(y) / sr
            probs = detector.frame_probs(y, sr)
            laughs = video_laughs(probs, utts, args)
        except Exception as e:
            stats["errors"] += 1
            if args.verbose:
                log(f"  error on video {vid}: {e}")
            continue
        stats["laughs"] += len(laughs)
        stats["caption_assisted"] += sum(1 for r in laughs if r["source"] != "audio")

        # ---- laughing clips: one per group of nearby laughs
        prev_end = 0.0
        for group in group_laughs(laughs, args.group_gap):
            if args.max_clips and len(writer.seen) >= args.max_clips:
                break
            stats["groups"] += 1
            g0, g1 = group[0]["start"], group[-1]["end"]
            win_s = max(0.0, prev_end, g0 - args.ctx_before)
            win_e = min(total, g1 + args.ctx_after)
            if win_e - win_s > args.max_len + 3 or g0 < win_s:
                stats["bad_length"] += 1
                continue
            f0, f1 = int(win_s * SED_FPS), int(win_e * SED_FPS)
            music = float(probs["music"][f0:f1].mean()) if f1 > f0 else 1.0
            crowd = float(probs["crowd"][f0:f1].mean()) if f1 > f0 else 1.0
            if music > args.max_music or crowd > args.max_crowd:
                stats["noisy"] += 1
                continue
            if not hindi_context(utts, win_s, win_e):
                stats["not_hindi"] += 1
                continue
            try:
                clip = make_clip(y, sr, win_s, win_e, group, get_asr(), args, stats)
                if clip is None:
                    continue
                clip_id = f"{vid}_{int(clip['abs_start'] * 100):07d}"
                if clip_id in writer.seen:
                    continue
                extra = {"video_id": vid, "video_start": round(clip["abs_start"], 2),
                         "video_end": round(clip["abs_end"], 2),
                         "caption": captions_between(utts, clip["abs_start"], clip["abs_end"]),
                         "music": round(music, 3), "crowd": round(crowd, 3),
                         "laugh_source": sorted({r["source"] for r in group}),
                         "audience_hint": any(r["audience"] for r in group) or crowd > 0.15,
                         "hindi_prob": clip["hindi_prob"], "asr_logprob": clip["asr_logprob"]}
                regs = [{k: r[k] for k in ("start", "end", "peak")} for r in clip["laughs"]]
                writer.write(clip_id, clip["audio"], sr, clip["transcript"], clip["tagged"],
                             regs, clip["words"], extra, shard)
                prev_end = clip["abs_end"]
                stats["kept"] += 1
                if args.verbose:
                    log(f"  {clip_id}: {clip['tagged']}")
            except Exception as e:
                stats["errors"] += 1
                if args.verbose:
                    log(f"  error on {vid} @ {g0:.1f}s: {e}")

        # ---- neutral clips: at most one per video, capped at --negative-ratio per laughing clip
        if args.negative_ratio > 0 and writer.neutral_n < args.negative_ratio * writer.laugh_n:
            candidates = build_clips(utts, total, args.min_len, min(args.max_len, 12.0), 1.0, 0.25)
            random.shuffle(candidates)
            for c in candidates[:5]:
                f0, f1 = int(c["start"] * SED_FPS), int(c["end"] * SED_FPS)
                if f1 <= f0 or probs["laugh"][f0:f1].max() >= args.assist_threshold:
                    continue
                if (probs["music"][f0:f1].mean() > args.max_music
                        or probs["crowd"][f0:f1].mean() > args.max_crowd):
                    continue
                try:
                    clip = make_clip(y, sr, c["start"], c["end"], [], get_asr(), args, stats)
                except Exception:
                    stats["errors"] += 1
                    continue
                if clip is None:
                    continue
                clip_id = f"{vid}_{int(clip['abs_start'] * 100):07d}"
                if clip_id in writer.seen:
                    continue
                extra = {"video_id": vid, "video_start": round(clip["abs_start"], 2),
                         "video_end": round(clip["abs_end"], 2), "caption": c["caption"],
                         "music": round(float(probs["music"][f0:f1].mean()), 3),
                         "crowd": round(float(probs["crowd"][f0:f1].mean()), 3)}
                writer.write(clip_id, clip["audio"], sr, clip["transcript"], clip["transcript"],
                             [], clip["words"], extra, shard)
                stats["neutral"] += 1
                break

        if stats["videos"] % 20 == 0:
            log(f"  {shard}: {stats['videos']} videos, {stats['kept']} laughing clips kept so far")
    return stats


def pick_device(requested: str) -> str:
    if requested != "auto":
        return requested
    try:
        import torch
        return "cuda" if torch.cuda.is_available() else "cpu"
    except ImportError:
        return "cpu"


def parse_args():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = p.add_argument_group("data source (Hindi only)")
    g.add_argument("--subset", default="hi000", choices=HINDI_SUBSETS, help="YODAS2 Hindi subset (default hi000)")
    g.add_argument("--num-shards", type=int, default=2, help="How many shards to process (default 2)")
    g.add_argument("--start-shard", type=int, default=0, help="Index of the first shard to use")
    g.add_argument("--shards-file", help="Use the shard numbers listed in this file, in order "
                   "(e.g. data/laugh-scan/top_shards.txt); --num-shards still limits how many")
    g.add_argument("--cache-dir", default="data/yodas2", help="Where shards are downloaded")
    g.add_argument("--hf-token", help="Hugging Face token (or HF_TOKEN env / hf auth login)")
    g.add_argument("--download-only", action="store_true", help="Only download shards, don't process")
    g.add_argument("--skip-download", action="store_true", help="Only use shards already in --cache-dir")
    g.add_argument("--delete-tars", action="store_true", help="Delete each shard's audio after processing")

    g = p.add_argument_group("output")
    g.add_argument("--out", default="data/laugh-dataset", help="Dataset folder (default data/laugh-dataset)")
    g.add_argument("--max-clips", type=int, default=0, help="Stop after this many clips in total (0 = no limit)")
    g.add_argument("--negative-ratio", type=float, default=0.2,
                   help="Neutral (no-laugh) clips to keep per laughing clip (default 0.2 = 1 per 5)")

    g = p.add_argument_group("clips")
    g.add_argument("--ctx-before", type=float, default=5.0, help="Seconds of speech kept before a laugh")
    g.add_argument("--ctx-after", type=float, default=4.0, help="Seconds of speech kept after a laugh")
    g.add_argument("--group-gap", type=float, default=3.0, help="Laughs closer than this share one clip")
    g.add_argument("--min-len", type=float, default=3.0, help="Shortest neutral clip in seconds")
    g.add_argument("--max-len", type=float, default=20.0, help="Longest clip in seconds")

    g = p.add_argument_group("detection")
    g.add_argument("--threshold", type=float, default=0.25, help="Laughter probability for an audio-only laugh")
    g.add_argument("--assist-threshold", type=float, default=0.1,
                   help="Lower threshold used where the captions mark a laugh, e.g. (हंसी)")
    g.add_argument("--min-laugh", type=float, default=0.2, help="Minimum laugh length in seconds")
    g.add_argument("--merge-gap", type=float, default=0.3, help="Merge laughs closer than this (seconds)")
    g.add_argument("--max-music", type=float, default=0.4, help="Skip clips with more background music than this")
    g.add_argument("--max-crowd", type=float, default=0.3, help="Skip clips with audience laughter/applause above this")
    g.add_argument("--min-words", type=int, default=3, help="Skip clips with fewer spoken words than this")
    g.add_argument("--min-hindi-prob", type=float, default=0.5,
                   help="Skip clips Whisper doesn't hear as Hindi (Hindi+Urdu probability below this)")
    g.add_argument("--min-logprob", type=float, default=-0.8,
                   help="Skip clips whose transcript Whisper is unsure of (gibberish / other language)")

    g = p.add_argument_group("transcription")
    g.add_argument("--whisper-model", default="large-v3-turbo",
                   help="faster-whisper model (default large-v3-turbo; 'medium' is faster but weaker in Hindi)")
    g.add_argument("--device", default="auto", help="cuda | cpu | auto")
    g.add_argument("--seed", type=int, default=0)
    g.add_argument("-v", "--verbose", action="store_true", help="Print every kept clip")
    return p.parse_args()


def main() -> None:
    args = parse_args()
    random.seed(args.seed)
    subset = args.subset
    cache_dir = Path(args.cache_dir)
    token = hf_token(args)

    if args.skip_download:
        shards = sorted(p.name[:-len(".tar.gz")]
                        for p in (cache_dir / "data" / subset / "audio").glob("*.tar.gz"))
        if not shards:
            raise SystemExit(f"No shards in {cache_dir / 'data' / subset / 'audio'}")
    else:
        available = list_shards(subset, token)
        log(f"{len(available)} Hindi shards available in {subset}")
        if args.shards_file:
            wanted = [ln.strip() for ln in Path(args.shards_file).read_text().splitlines() if ln.strip()]
            unknown = [s for s in wanted if s not in set(available)]
            if unknown:
                raise SystemExit(f"Shards not in {subset}: {unknown[:5]}")
            prog = Path(args.out) / "progress.json"   # skip finished ones before limiting
            done_now = set(json.loads(prog.read_text()).get("done_shards", [])) if prog.exists() else set()
            wanted = [s for s in wanted if f"{subset}/{s}" not in done_now]
            shards = wanted[:args.num_shards]
            log(f"Using {len(shards)} shard(s) from {args.shards_file}: {', '.join(shards)}")
        else:
            shards = available[args.start_shard:args.start_shard + args.num_shards]

    if args.download_only:
        for n in shards:
            download_shard(subset, n, cache_dir, token)
        log(f"Downloaded {len(shards)} shard(s) to {cache_dir}")
        return

    device = pick_device(args.device)
    writer = DatasetWriter(Path(args.out))
    done = writer.done_shards()
    log(f"Hindi ({subset}) | device: {device} | output: {args.out} | "
        f"{writer.laugh_n} laughing + {writer.neutral_n} neutral clips already in dataset")
    detector = SoundDetector(device)

    asr_holder: dict = {}

    def get_asr() -> Transcriber:   # loaded lazily, only once a clip needs it
        if "asr" not in asr_holder:
            asr_holder["asr"] = Transcriber(args.whisper_model, device)
        return asr_holder["asr"]

    totals: dict[str, int] = {}
    try:
        for i, n in enumerate(shards, 1):
            shard = f"{subset}/{n}"
            if shard in done:
                log(f"[{i}/{len(shards)}] {shard} already processed, skipping")
                continue
            if args.skip_download:
                audio_tar, text_json = (cache_dir / p for p in shard_paths(subset, n))
            else:
                audio_tar, text_json = download_shard(subset, n, cache_dir, token)
            log(f"[{i}/{len(shards)}] Processing {shard}")
            t0 = time.time()
            stats = process_shard(Path(audio_tar), Path(text_json), shard, args, writer, detector, get_asr)
            for k, v in stats.items():
                totals[k] = totals.get(k, 0) + v
            log(f"[{i}/{len(shards)}] {shard}: {stats} ({time.time() - t0:.0f}s)")
            if args.max_clips and len(writer.seen) >= args.max_clips:
                log("Reached --max-clips, stopping")
                break
            writer.mark_done(shard)
            if args.delete_tars:
                Path(audio_tar).unlink(missing_ok=True)
    finally:
        writer.close()
    log(f"Done. Totals: {totals}. Dataset has {writer.laugh_n} laughing + {writer.neutral_n} neutral clips "
        f"in {args.out}")
    log("Source: YODAS2 Hindi (CC BY 3.0) - keep attribution when you ship.")


if __name__ == "__main__":
    main()
