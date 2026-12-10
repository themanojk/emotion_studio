#!/usr/bin/env python3
"""
Find laughing speech in a folder of audio files, tag it, and work out WHO laughed.

For every audio file in --input (any format ffmpeg can read):
  1. Sound-event detection (PANNs) finds laughter frame by frame, plus music and
     crowd noise.
  2. Speaker diarization finds who speaks when:
       pyannote  - pyannote/speaker-diarization-community-1 (best; needs HF_TOKEN and
                   accepting the model's terms on Hugging Face)
       lite      - built-in fallback: ECAPA voice embeddings + clustering
  3. Every speaker gets a voice fingerprint (ECAPA). Fingerprints are matched across
     files, so the same person keeps the same id (spk_001, spk_002, ...) in every file.
     Put reference recordings in --known-speakers (e.g. manoj.wav) to get names.
  4. Each laugh is given to the speaker whose voice it overlaps (the "owner").
     Laughs owned by someone else (an audience, the other person) never end up
     tagged in a clip of this speaker, and clips containing them are skipped.
  5. Around each laugh the owner's own speech is transcribed (Vosk Hindi model by
     default, word timestamps; --asr whisper for faster-whisper), cut to whole words,
     and tagged:
       tagged/<id>.txt   "मुझे <laugh> बहुत हंसी आ गई"
       metadata          tagged_detailed: "<laughing> मुझे बहुत </laughing> ..." for
                         words spoken while laughing, <laugh> for laughs between words
  6. Optional neutral clips of the same speakers (--neutral-ratio).

Output (default data/laugh-speakers/):
  clips/<speaker>/<id>.wav        one folder per speaker
  transcripts/<id>.txt, tagged/<id>.txt
  metadata.csv / metadata.jsonl   speaker, source file + times, laughs (type, owner
                                  confidence), overlap, music, language checks
  speakers/registry.json          every speaker: name, files, clips, seconds
  speakers/<speaker>/reference.wav  ~10 s of that voice, to hear who it is
  diarization/<file>.rttm         who spoke when, per file (standard RTTM)
  progress.json                   files already done (re-running resumes)

  python scripts/laugh_speakers.py --input ~/Recordings/podcasts
  python scripts/laugh_speakers.py --input learn.mp3 --at 17:09,41:39          # exactly these moments
  python scripts/laugh_speakers.py --input learn.mp3 --moments ~/Downloads/learn_laughs.json   # from the review page
  python scripts/laugh_speakers.py --input ./audio --vosk-model vosk-model-small-hi-0.22   # low-memory Macs
  python scripts/laugh_speakers.py --input ./audio --known-speakers ./voices --num-speakers 2 -v
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import random
import re
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_laugh_dataset as bl  # noqa: E402
from build_laugh_dataset import (SED_FPS, SoundDetector, Transcriber, clean_words,  # noqa: E402
                                 find_laugh_regions, is_hindi, log, pick_device, resample,
                                 shift, tag_words)

AUDIO_EXTS = {".wav", ".mp3", ".m4a", ".flac", ".ogg", ".opus", ".webm", ".mp4", ".aac",
              ".wma", ".mkv", ".mov", ".aiff", ".aif"}
EMB_SR = 16000
DEFAULT_DIAR_MODEL = "pyannote/speaker-diarization-community-1"
CSV_FIELDS = ["id", "clip", "speaker", "speaker_name", "transcript", "tagged", "duration",
              "laugh_count", "laugh_types", "laugh_peak", "owner_confidence", "other_speech",
              "source_file", "source_start", "source_end"]


# ------------------------------------------------------------------------- audio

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


# --------------------------------------------------------------- laugh finding

def parse_time(t: str) -> float:
    """'17:09', '0:17:09', '1029' or '1029.5' -> seconds."""
    t = t.strip()
    parts = t.split(":")
    sec = 0.0
    for p in parts:
        sec = sec * 60 + float(p)
    return sec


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
    return [{"start": round(a / SED_FPS, 2), "end": round(b / SED_FPS, 2), "peak": round(float(prob[a:b].max()), 3)}
            for a, b in merged if (b - a) / SED_FPS >= min_dur]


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
        if end - start < 0.3:   # too short to cut: centre 0.3 s on the peak
            c = p / SED_FPS
            start, end = max(0.0, c - 0.15), min(total, c + 0.15)
        out.append({"start": round(start, 2), "end": round(end, 2), "peak": round(float(prob[p]), 3),
                    "source": "marked", "marked_at": round(s, 2)})
    out.sort(key=lambda r: r["start"])
    merged: list[dict] = []
    for r in out:   # two marks on the same laugh -> one region
        if merged and r["start"] <= merged[-1]["end"]:
            merged[-1]["end"] = max(merged[-1]["end"], r["end"])
            merged[-1]["peak"] = max(merged[-1]["peak"], r["peak"])
        else:
            merged.append(r)
    return merged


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


# ------------------------------------------------------------- speaker embedding

class SpeakerEmbedder:
    """ECAPA voice fingerprints (speechbrain/spkrec-ecapa-voxceleb, Apache-2.0)."""

    def __init__(self, device: str):
        try:
            from speechbrain.inference.speaker import EncoderClassifier
        except ImportError:   # speechbrain < 1.0
            from speechbrain.pretrained import EncoderClassifier
        self.model = EncoderClassifier.from_hparams(
            source="speechbrain/spkrec-ecapa-voxceleb",
            savedir=str(Path.home() / ".cache" / "laugh-speakers" / "ecapa"),
            run_opts={"device": "cuda" if device == "cuda" else "cpu"})

    def embed_many(self, segs: list[np.ndarray]) -> np.ndarray:
        import torch
        length = max(len(s) for s in segs)
        batch = np.zeros((len(segs), length), dtype=np.float32)
        rel = []
        for i, s in enumerate(segs):
            batch[i, :len(s)] = s
            rel.append(len(s) / length)
        with torch.no_grad():
            e = self.model.encode_batch(torch.from_numpy(batch), torch.tensor(rel))
        v = e.reshape(len(segs), -1).cpu().numpy().astype(np.float32)
        return v / (np.linalg.norm(v, axis=1, keepdims=True) + 1e-9)

    def embed(self, y16: np.ndarray) -> np.ndarray:
        return self.embed_many([y16])[0]


class SpeakerRegistry:
    """Voice fingerprints of every speaker seen so far, matched across files and runs."""

    def __init__(self, folder: Path, threshold: float):
        self.dir = folder
        self.dir.mkdir(parents=True, exist_ok=True)
        self.threshold = threshold
        self.meta_path = folder / "registry.json"
        self.emb_path = folder / "embeddings.npz"
        self.meta: dict = json.loads(self.meta_path.read_text()) if self.meta_path.exists() else {}
        self.emb: dict[str, np.ndarray] = {}
        if self.emb_path.exists():
            with np.load(self.emb_path) as z:
                self.emb = {k: z[k] for k in z.files}

    def _new_id(self) -> str:
        n = 1 + sum(1 for k in self.meta if re.fullmatch(r"spk_\d{3,}", k))
        while f"spk_{n:03d}" in self.meta:
            n += 1
        return f"spk_{n:03d}"

    def best(self, vec: np.ndarray) -> tuple[str | None, float]:
        best_id, best_sim = None, -1.0
        for sid, c in self.emb.items():
            sim = float(np.dot(vec, c) / (np.linalg.norm(c) + 1e-9))
            if sim > best_sim:
                best_id, best_sim = sid, sim
        return best_id, best_sim

    def enroll(self, name: str, vec: np.ndarray, source: str) -> str:
        sid = "spk_" + slug(name).lower()
        self.emb[sid] = vec
        entry = self.meta.setdefault(sid, {"name": name, "files": [], "clips": 0, "laugh_clips": 0,
                                           "seconds": 0.0, "weight": 0.0})
        entry["name"] = name
        entry["enrolled_from"] = source
        entry["weight"] = max(entry.get("weight", 0.0), 30.0)
        return sid

    def assign(self, vec: np.ndarray, seconds: float, source: str) -> tuple[str, float]:
        sid, sim = self.best(vec)
        if sid is None or sim < self.threshold:
            sid, sim = self._new_id(), 1.0
            self.emb[sid] = vec
            self.meta[sid] = {"name": None, "files": [], "clips": 0, "laugh_clips": 0,
                              "seconds": 0.0, "weight": 0.0}
        else:   # move the centroid towards the new evidence
            w = self.meta[sid].get("weight", 1.0)
            c = self.emb[sid] * w + vec * seconds
            self.emb[sid] = c / (np.linalg.norm(c) + 1e-9)
        entry = self.meta[sid]
        entry["weight"] = entry.get("weight", 0.0) + seconds
        if source not in entry["files"]:
            entry["files"].append(source)
        return sid, sim

    def count_clip(self, sid: str, seconds: float, laughing: bool) -> None:
        e = self.meta.setdefault(sid, {"name": None, "files": [], "clips": 0, "laugh_clips": 0,
                                       "seconds": 0.0, "weight": 0.0})
        e["clips"] += 1
        e["laugh_clips"] += int(laughing)
        e["seconds"] = round(e["seconds"] + seconds, 2)

    def name(self, sid: str) -> str | None:
        return (self.meta.get(sid) or {}).get("name")

    def save(self) -> None:
        self.meta_path.write_text(json.dumps(self.meta, ensure_ascii=False, indent=1), encoding="utf-8")
        if self.emb:
            np.savez(self.emb_path, **self.emb)


# --------------------------------------------------------------------- diarization

def _turns_from(ann) -> list[tuple[float, float, str]]:
    out = []
    if hasattr(ann, "itertracks"):
        for seg, _, label in ann.itertracks(yield_label=True):
            out.append((float(seg.start), float(seg.end), str(label)))
    else:
        for item in ann:
            out.append((float(item[0].start), float(item[0].end), str(item[-1])))
    return out


class PyannoteDiarizer:
    name = "pyannote"

    def __init__(self, model: str, token: str | None, device: str):
        import torch
        from pyannote.audio import Pipeline
        try:
            pipe = Pipeline.from_pretrained(model, token=token)
        except TypeError:   # pyannote.audio 3.x
            pipe = Pipeline.from_pretrained(model, use_auth_token=token)
        if pipe is None:
            raise RuntimeError(f"Could not load {model}: accept its terms on Hugging Face and set HF_TOKEN")
        if device == "cuda":
            pipe.to(torch.device("cuda"))
        self.pipe = pipe

    def __call__(self, y16: np.ndarray, **kw) -> list[tuple[float, float, str]]:
        import torch
        kw = {k: v for k, v in kw.items() if v}
        out = self.pipe({"waveform": torch.from_numpy(y16).float().unsqueeze(0), "sample_rate": EMB_SR}, **kw)
        ann = getattr(out, "speaker_diarization", None)
        return _turns_from(ann if ann is not None else out)


class LiteDiarizer:
    """Fallback: ECAPA embeddings on 1.5 s windows, agglomerative clustering."""
    name = "lite"

    def __init__(self, embedder: SpeakerEmbedder, threshold: float):
        self.embedder = embedder
        self.threshold = threshold

    def __call__(self, y16: np.ndarray, num_speakers=None, **_) -> list[tuple[float, float, str]]:
        win, hop = 1.5, 0.75
        W, H = int(win * EMB_SR), int(hop * EMB_SR)
        if len(y16) < W:
            return [(0.0, len(y16) / EMB_SR, "S0")]
        starts = list(range(0, len(y16) - W + 1, H))
        rms = np.array([float(np.sqrt(np.mean(y16[s:s + W] ** 2))) for s in starts])
        gate = max(0.005, 0.3 * float(np.percentile(rms, 90)))
        keep = [i for i, r in enumerate(rms) if r >= gate]
        if len(keep) < 2:
            return [(starts[i] / EMB_SR, (starts[i] + W) / EMB_SR, "S0") for i in keep]
        embs = []
        for k in range(0, len(keep), 64):
            embs.append(self.embedder.embed_many([y16[starts[i]:starts[i] + W] for i in keep[k:k + 64]]))
        E = np.concatenate(embs)
        from sklearn.cluster import AgglomerativeClustering
        params = dict(linkage="average")
        if num_speakers:
            params["n_clusters"] = int(num_speakers)
        else:
            params.update(n_clusters=None, distance_threshold=1.0 - self.threshold)
        try:
            labels = AgglomerativeClustering(metric="cosine", **params).fit_predict(E)
        except TypeError:   # older scikit-learn
            labels = AgglomerativeClustering(affinity="cosine", **params).fit_predict(E)
        turns: list[list] = []
        for i, lab in zip(keep, labels):
            c = (starts[i] + W / 2) / EMB_SR
            t0, t1 = c - hop / 2, c + hop / 2
            if turns and turns[-1][2] == f"S{lab}" and t0 - turns[-1][1] <= hop:
                turns[-1][1] = t1
            else:
                turns.append([t0, t1, f"S{lab}"])
        return [(max(0.0, a), b, c) for a, b, c in turns]


# -------------------------------------------------------------------- transcription

class VoskASR:
    """Vosk/Kaldi offline recognizer (Apache-2.0). Default: the big Hindi model."""
    name = "vosk"

    def __init__(self, model: str):
        from vosk import Model, SetLogLevel
        SetLogLevel(-1)
        path = Path(model).expanduser()
        log(f"Loading Vosk model {model} (first run downloads it to ~/.cache/vosk)")
        self.model = Model(str(path)) if path.exists() else Model(model_name=model)
        self.last_confidence = 0.0

    def hindi_prob(self, y: np.ndarray, sr: int) -> None:
        return None   # Vosk has no language identification; the Hindi model only writes Hindi

    def words(self, y: np.ndarray, sr: int) -> list[dict]:
        from vosk import KaldiRecognizer
        rec = KaldiRecognizer(self.model, EMB_SR)
        rec.SetWords(True)
        pcm = (np.clip(resample(y, sr, EMB_SR), -1.0, 1.0) * 32767).astype("<i2").tobytes()
        results = []
        for i in range(0, len(pcm), 8000):          # 0.25 s chunks
            if rec.AcceptWaveform(pcm[i:i + 8000]):
                results.append(json.loads(rec.Result()))
        results.append(json.loads(rec.FinalResult()))
        out, confs = [], []
        for r in results:
            for w in r.get("result", []):
                text = str(w.get("word", "")).strip()
                if text and text not in ("[unk]", "<unk>"):
                    out.append({"start": round(float(w["start"]), 2), "end": round(float(w["end"]), 2), "word": text})
                    confs.append(float(w.get("conf", 1.0)))
        self.last_confidence = float(np.mean(confs)) if confs else 0.0
        return out

    def confident(self, args) -> bool:
        return self.last_confidence >= args.min_word_conf

    def confidence(self) -> float:
        return round(self.last_confidence, 3)


class WhisperASR(Transcriber):
    name = "whisper"

    def confident(self, args) -> bool:
        return getattr(self, "last_logprob", 0.0) >= args.min_logprob

    def confidence(self) -> float:
        return round(math.exp(getattr(self, "last_logprob", 0.0)), 3)


# ------------------------------------------------------------------ attribution

def overlap(a0: float, a1: float, b0: float, b1: float) -> float:
    return max(0.0, min(a1, b1) - max(a0, b0))


def speaker_at(turns: list[dict], t0: float, t1: float) -> str | None:
    acc: dict[str, float] = {}
    for t in turns:
        o = overlap(t0, t1, t["start"], t["end"])
        if o > 0:
            acc[t["speaker"]] = acc.get(t["speaker"], 0.0) + o
    return max(acc, key=acc.get) if acc else None


def other_speech(turns: list[dict], owner: str, t0: float, t1: float) -> float:
    """Fraction of [t0, t1] where someone other than `owner` is speaking."""
    spans = sorted((max(t0, t["start"]), min(t1, t["end"])) for t in turns
                   if t["speaker"] != owner and t["end"] > t0 and t["start"] < t1)
    covered, cur_s, cur_e = 0.0, None, None
    for s, e in spans:
        if cur_e is None or s > cur_e:
            if cur_e is not None:
                covered += cur_e - cur_s
            cur_s, cur_e = s, e
        else:
            cur_e = max(cur_e, e)
    if cur_e is not None:
        covered += cur_e - cur_s
    return covered / max(1e-6, t1 - t0)


def attribute_laughs(laughs: list[dict], turns: list[dict]) -> None:
    """Give each laugh an owner. Score = overlap x (1 + share of that turn the laugh fills),
    so a short burst that is mostly laughter (someone laughing while another person talks)
    belongs to the person who made it, not to the main speaker underneath."""
    for lg in laughs:
        acc: dict[str, float] = {}
        for t in turns:
            o = overlap(lg["start"] - 0.1, lg["end"] + 0.1, t["start"], t["end"])
            if o > 0:
                fill = o / max(0.05, t["end"] - t["start"])
                acc[t["speaker"]] = acc.get(t["speaker"], 0.0) + o * (1.0 + fill)
        if acc:
            ranked = sorted(acc.items(), key=lambda kv: -kv[1])
            lg["owner"] = ranked[0][0]
            total = sum(acc.values())
            lg["owner_confidence"] = round(ranked[0][1] / total, 2)
            lg["ambiguous"] = len(ranked) > 1 and ranked[1][1] >= 0.8 * ranked[0][1]
        else:   # laugh in a pause: most likely whoever just spoke
            before = [t for t in turns if 0 <= lg["start"] - t["end"] <= 0.75]
            if before:
                lg["owner"] = max(before, key=lambda t: t["end"])["speaker"]
                lg["owner_confidence"] = 0.5
            else:
                lg["owner"], lg["owner_confidence"] = None, 0.0
            lg["ambiguous"] = False


def group_by_owner(laughs: list[dict], gap: float) -> list[list[dict]]:
    groups: list[list[dict]] = []
    for lg in sorted((l for l in laughs if l.get("owner")), key=lambda l: l["start"]):
        if groups and groups[-1][-1]["owner"] == lg["owner"] and lg["start"] - groups[-1][-1]["end"] <= gap:
            groups[-1].append(lg)
        else:
            groups.append([lg])
    return groups


def _ov(w: dict, r: dict, m: float = 0.05) -> bool:
    return w["start"] < r["end"] - m and w["end"] > r["start"] + m


def tag_detailed(words: list[dict], regs: list[dict]) -> str:
    """<laughing> … </laughing> around words spoken while laughing, <laugh> for laughs between words."""
    gap_regs = [r for r in regs if not any(_ov(w, r) for w in words)]
    positions = {next((i for i, w in enumerate(words) if w["start"] >= r["start"]), len(words)) for r in gap_regs}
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


# ----------------------------------------------------------------------- writer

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
        self.progress = json.loads(self.progress_path.read_text()) if self.progress_path.exists() else {"files": {}}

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
        lines = [f"SPEAKER {slug(name)} 1 {t['start']:.3f} {t['end'] - t['start']:.3f} <NA> <NA> {t['speaker']} <NA> <NA>"
                 for t in turns]
        (self.out / "diarization" / f"{slug(name)}.rttm").write_text("\n".join(lines) + "\n")

    def close(self) -> None:
        self.csv_f.close()
        self.jsonl_f.close()


# ------------------------------------------------------------------ clip building

def make_clip(y, sr, win_s, win_e, owner, laughs, turns, all_laughs, asr, args, stats) -> dict | None:
    """Transcribe [win_s, win_e], keep only the owner's own run of words around the laughs."""
    seg = y[int(win_s * sr):int(win_e * sr)]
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
    for t in others:   # never start or end inside someone else's turn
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
    others_laughing = [l for l in all_laughs if l.get("owner") != owner and overlap(a0, a1, l["start"], l["end"]) > 0.15]
    if others_laughs_block(others_laughing, args):
        stats["other_laugh"] += 1
        return None
    transcript = " ".join(w["word"] for w in own)
    if args.language == "hi" and not is_hindi(transcript):
        stats["not_language"] += 1
        return None
    own_c = [{k: w[k] for k in ("start", "end", "word")} for w in shift(own, cs)]
    regs = []
    for r in shift(rel, cs):
        rr = {"start": r["start"], "end": r["end"], "peak": r["peak"], "marked_at": r.get("marked_at"),
              "owner_confidence": r.get("owner_confidence"), "ambiguous": r.get("ambiguous", False),
              "source": r.get("source", "audio")}
        rr["type"] = "speech_laugh" if any(_ov(w, rr) for w in own_c) else "laugh"
        regs.append(rr)
    return {"audio": seg[int(cs * sr):int(ce * sr)], "abs_start": a0, "abs_end": a1, "words": own_c,
            "laughs": regs, "transcript": transcript,
            "tagged": tag_words(own_c, regs) if regs else transcript,
            "tagged_detailed": tag_detailed(own_c, regs) if regs else transcript,
            "other_speech": round(other, 3), "hindi_prob": None if p_hi is None else round(p_hi, 3),
            "asr_confidence": asr.confidence()}


def others_laughs_block(others: list[dict], args) -> bool:
    return bool(others) and not args.keep_mixed


def process_file(path: Path, rel_name: str, ctx: dict, args, writer: Writer, stats_total: dict,
                 marked: list[float] | None = None) -> dict:
    stats = {k: 0 for k in ("laughs", "owned", "ambiguous", "groups", "noisy", "not_language",
                            "low_confidence", "few_words", "bad_length", "overlap", "other_laugh",
                            "kept", "neutral", "errors")}
    log(f"step: laughter {rel_name}")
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
    raw = diarize_around(y16, total, laughs, ctx, args)
    local: dict[str, list[tuple[float, float]]] = {}
    for a, b, lab in raw:
        if b - a > 0.05:
            local.setdefault(lab, []).append((a, b))
    mapping: dict[str, str] = {}
    log(f"step: voices ({len(local)} speaker(s) found)")
    for lab, spans in local.items():
        spans = sorted(spans, key=lambda s: s[1] - s[0], reverse=True)
        pieces, secs = [], 0.0
        for a, b in spans:
            if b - a < 0.4:
                continue
            pieces.append(y16[int(a * EMB_SR):int(b * EMB_SR)])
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
            sf.write(ref, sample[:EMB_SR * 10], EMB_SR, subtype="PCM_16")
        if args.verbose:
            log(f"  {rel_name}: {lab} -> {sid} (similarity {sim:.2f}, {secs:.0f}s of speech)")
    turns = sorted(({"start": a, "end": b, "speaker": mapping.get(lab, "unknown")} for a, b, lab in raw
                    if b - a > 0.05), key=lambda t: t["start"])
    turns = [t for t in turns if t["speaker"] != "unknown"]
    writer.write_rttm(rel_name, turns)

    attribute_laughs(laughs, turns)
    for lg in laughs:   # a laugh you marked is never dropped for lack of an owner: nearest turn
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
        log(f"step: clip {gi}/{len(groups)} at {hhmmss(group[0]['start'])}")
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
            if args.verbose or marked:
                log(f"  error at {hhmmss(g0)}: {e}")
            continue
        if clip is None:
            if marked or args.verbose:
                why = next((k for k in stats if stats[k] != before.get(k)), "unknown")
                log(f"  {hhmmss(g0)} ({owner}): skipped - {REASONS.get(why, why)}")
            continue
        cid = f"{file_stem}_{int(clip['abs_start'] * 100):08d}"
        if cid in writer.seen:
            log(f"  {hhmmss(g0)}: already in the dataset as {cid}")
            continue
        rec = _record(cid, owner, reg, clip, rel_name, music, crowd)
        writer.write(rec, clip["audio"], sr)
        reg.count_clip(owner, rec["duration"], True)
        prev_end[owner] = clip["abs_end"]
        kept_spans.append((clip["abs_start"], clip["abs_end"]))
        laughing_speakers.add(owner)
        stats["kept"] += 1
        if args.verbose:
            where = f" (marked {', '.join(hhmmss(l['marked_at']) for l in group if 'marked_at' in l)})" if marked else ""
            log(f"  [{owner}] {cid}{where}: {clip['tagged']}")

    # ---- neutral clips of the same voices, for balance
    if args.neutral_ratio > 0 and laughing_speakers and not marked:
        cands = [t for t in turns if t["speaker"] in laughing_speakers and 3.0 <= t["end"] - t["start"] <= 12.0]
        random.shuffle(cands)
        for t in cands:
            if writer.neutral_n >= args.neutral_ratio * writer.laugh_n:
                break
            f0, f1 = int(t["start"] * SED_FPS), int(t["end"] * SED_FPS)
            if f1 <= f0 or probs["laugh"][f0:f1].max() >= min(args.assist_threshold, 0.5 * args.threshold):
                continue
            if any(overlap(t["start"] - 1.0, t["end"] + 1.0, l["start"], l["end"]) > 0 for l in laughs):
                continue   # no laugh anywhere near a neutral clip
            if any(overlap(t["start"], t["end"], a, b) > 0 for a, b in kept_spans):
                continue   # never re-use audio that is already in a clip
            music = float(probs["music"][f0:f1].mean())
            crowd = float(probs["crowd"][f0:f1].mean())
            if music > args.max_music or crowd > args.max_crowd:
                continue
            try:
                clip = make_clip(y, sr, t["start"], t["end"], t["speaker"], [], turns, laughs, asr, args, stats)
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


def hhmmss(t: float) -> str:
    t = int(t)
    return f"{t // 3600:d}:{t % 3600 // 60:02d}:{t % 60:02d}"


def diarize_around(y16: np.ndarray, total: float, laughs: list[dict], ctx: dict, args) -> list[tuple[float, float, str]]:
    """Speaker turns, but only where they matter.
    --num-speakers 1: no diarization at all (the whole file is one voice).
    Otherwise only --diar-context seconds around each laugh are analysed (or the whole file
    when those windows cover most of it / --diarize-all is set). Each window's speakers are
    matched by voice afterwards, so ids stay consistent across windows and files."""
    if args.num_speakers == 1:
        log("step: diarization skipped (1 speaker)")
        return [(0.0, total, "S0")]
    wins: list[list[float]] = []
    if not args.diarize_all and laughs:
        for lg in sorted(laughs, key=lambda l: l["start"]):
            a, b = max(0.0, lg["start"] - args.diar_context), min(total, lg["end"] + args.diar_context)
            if wins and a <= wins[-1][1]:
                wins[-1][1] = max(wins[-1][1], b)
            else:
                wins.append([a, b])
    covered = sum(b - a for a, b in wins)
    if not wins or covered > 0.7 * total:
        wins = [[0.0, total]]
    kw = dict(num_speakers=args.num_speakers, min_speakers=args.min_speakers, max_speakers=args.max_speakers)
    raw: list[tuple[float, float, str]] = []
    for i, (a, b) in enumerate(wins, 1):
        log(f"step: diarization part {i}/{len(wins)} ({(b - a) / 60:.1f} of {total / 60:.1f} min)")
        seg = y16[int(a * EMB_SR):int(b * EMB_SR)]
        for s0, s1, lab in ctx["diarizer"](seg, **kw):
            raw.append((a + s0, a + s1, f"W{i}_{lab}"))
    return raw


def _record(cid, owner, reg, clip, rel_name, music, crowd) -> dict:
    laughs = clip["laughs"]
    return {
        "id": cid, "speaker": owner, "speaker_name": reg.name(owner) or "",
        "transcript": clip["transcript"], "tagged": clip["tagged"], "tagged_detailed": clip["tagged_detailed"],
        "duration": round(clip["abs_end"] - clip["abs_start"], 2),
        "laugh_count": len(laughs), "laugh_types": ",".join(sorted({l["type"] for l in laughs})),
        "laugh_peak": max((l["peak"] for l in laughs), default=0.0),
        "owner_confidence": min((l["owner_confidence"] or 0 for l in laughs), default=None) if laughs else None,
        "owner_ambiguous": any(l.get("ambiguous") for l in laughs),
        "other_speech": clip["other_speech"], "music": round(music, 3), "crowd": round(crowd, 3),
        "hindi_prob": clip["hindi_prob"], "asr_confidence": clip["asr_confidence"],
        "source_file": rel_name, "source_start": round(clip["abs_start"], 2), "source_end": round(clip["abs_end"], 2),
        "video_start": round(clip["abs_start"], 2),
        "laughs": laughs, "words": clip["words"],
    }


# ---------------------------------------------------------------------------- main

def parse_args():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = p.add_argument_group("input / output")
    g.add_argument("--input", required=True, help="An audio file, or a folder of them (searched recursively)")
    g.add_argument("--no-recursive", action="store_true", help="Only the top level of --input")
    g.add_argument("--out", default="data/laugh-speakers", help="Output folder (default data/laugh-speakers)")
    g.add_argument("--max-files", type=int, default=0, help="Stop after this many files (0 = all)")
    g.add_argument("--redo", action="store_true", help="Process files again even if already done")
    g.add_argument("--language", default="hi", help="Speech language for Whisper: hi (default), en, mr, ... or auto")
    g.add_argument("--neutral-ratio", type=float, default=0.2,
                   help="Neutral clips of the same speakers per laughing clip (default 0.2)")

    g = p.add_argument_group("speakers")
    g.add_argument("--diarizer", default="auto", choices=["auto", "pyannote", "lite"],
                   help="auto = pyannote if installed and HF_TOKEN works, else lite")
    g.add_argument("--diarization-model", default=DEFAULT_DIAR_MODEL)
    g.add_argument("--num-speakers", type=int, help="Exact number of speakers per file, if known")
    g.add_argument("--min-speakers", type=int)
    g.add_argument("--max-speakers", type=int)
    g.add_argument("--speaker-threshold", type=float, default=0.55,
                   help="Voice similarity (0-1) to treat two voices as the same person across files")
    g.add_argument("--known-speakers", help="Folder of reference recordings named after people, e.g. manoj.wav")
    g.add_argument("--diar-context", type=float, default=45.0,
                   help="Seconds around each laugh analysed for speakers (default 45)")
    g.add_argument("--diarize-all", action="store_true",
                   help="Diarize files even when they contain no laughter (builds the speaker registry)")
    g.add_argument("--hf-token", help="Hugging Face token (or HF_TOKEN env)")

    g = p.add_argument_group("laughter")
    g.add_argument("--threshold", type=float, default=0.08,
                   help="Laughter score threshold for automatic detection (default 0.08; quiet chuckles score 0.05-0.15)")
    g.add_argument("--at", help="Exact moments to cut, e.g. 17:09,41:39 or 0:17:09 (single file only)")
    g.add_argument("--moments", help="JSON exported from the diagnose page (\"Export marked laughs\"): only those moments")
    g.add_argument("--assist-threshold", type=float, default=0.1, help="Below this a stretch counts as laugh-free")
    g.add_argument("--min-laugh", type=float, default=0.1, help="Minimum laugh length (s)")
    g.add_argument("--merge-gap", type=float, default=0.3, help="Merge laughs closer than this (s)")
    g.add_argument("--group-gap", type=float, default=2.0, help="Laughs of one speaker closer than this share a clip")
    g.add_argument("--keep-mixed", action="store_true",
                   help="Keep clips where someone else also laughs (default: skip them)")

    g = p.add_argument_group("clips")
    g.add_argument("--ctx-before", type=float, default=5.0)
    g.add_argument("--ctx-after", type=float, default=4.0)
    g.add_argument("--max-len", type=float, default=20.0)
    g.add_argument("--min-words", type=int, default=3)
    g.add_argument("--max-overlap", type=float, default=0.15,
                   help="Skip clips where other speakers talk over more than this fraction")
    g.add_argument("--max-music", type=float, default=0.4)
    g.add_argument("--max-crowd", type=float, default=0.3)
    g.add_argument("--min-hindi-prob", type=float, default=0.5)
    g.add_argument("--min-logprob", type=float, default=-0.8, help="Whisper only: transcript confidence floor")

    g = p.add_argument_group("transcription")
    g.add_argument("--asr", default="vosk", choices=["vosk", "whisper"], help="Transcriber (default vosk)")
    g.add_argument("--vosk-model", default="vosk-model-hi-0.22",
                   help="Vosk model name or local folder (default the big Hindi model; "
                        "vosk-model-small-hi-0.22 needs far less memory)")
    g.add_argument("--min-word-conf", type=float, default=0.6,
                   help="Vosk: skip clips whose average word confidence is below this")
    g.add_argument("--whisper-model", default="large-v3-turbo")
    g.add_argument("--device", default="auto", help="cuda | cpu | auto")
    g.add_argument("--seed", type=int, default=0)
    g.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args()


def build_diarizer(args, embedder, device):
    token = args.hf_token or os.environ.get("HF_TOKEN")
    if args.diarizer in ("auto", "pyannote"):
        try:
            d = PyannoteDiarizer(args.diarization_model, token, device)
            log(f"Diarizer: pyannote ({args.diarization_model})")
            return d
        except Exception as e:
            if args.diarizer == "pyannote":
                raise SystemExit(f"pyannote could not load: {e}")
            log(f"pyannote not available ({str(e).splitlines()[0][:120]}) - using the built-in lite diarizer")
    log("Diarizer: lite (ECAPA + clustering)")
    return LiteDiarizer(embedder, args.speaker_threshold)


def main() -> None:
    args = parse_args()
    random.seed(args.seed)
    args.language = args.language.lower()
    bl.LANGUAGE = None if args.language == "auto" else args.language
    src = Path(args.input).expanduser()
    if src.is_file():                       # a single audio file
        files, src = [src], src.parent
    elif src.is_dir():
        files = list_audio(src, not args.no_recursive)
    else:
        raise SystemExit(f"Not found: {src}")
    if args.max_files:
        files = files[:args.max_files]
    if not files:
        raise SystemExit(f"No audio files found in {src}")

    marks = load_moments(args, files)
    if marks:
        files = [f for f in files if f.name in marks]
        if not files:
            raise SystemExit(f"None of the marked files ({', '.join(marks)}) are in {args.input}")
        args.redo = True   # marked moments always re-cut
        log("Using your marked moments: " + "; ".join(f"{k}: {', '.join(hhmmss(t) for t in v)}" for k, v in marks.items()))
    device = pick_device(args.device)
    out = Path(args.out)
    writer = Writer(out)
    registry = SpeakerRegistry(out / "speakers", args.speaker_threshold)
    log(f"{len(files)} audio files in {src} | language {args.language} | asr {args.asr} | device {device} | "
        f"{writer.laugh_n} laughing + {writer.neutral_n} neutral clips already in {out}")

    embedder = SpeakerEmbedder(device)
    if args.known_speakers:
        for ref in list_audio(Path(args.known_speakers).expanduser(), False):
            y, sr = load_audio(ref)
            sid = registry.enroll(ref.stem, embedder.embed(resample(y, sr, EMB_SR)), ref.name)
            log(f"Enrolled known speaker '{ref.stem}' as {sid}")
        registry.save()

    asr_holder: dict = {}

    def get_asr():
        if "asr" not in asr_holder:
            if args.asr == "vosk":
                if args.language not in ("hi", "auto"):
                    log(f"Note: --language {args.language} with Vosk: use a Vosk model for that language")
                asr_holder["asr"] = VoskASR(args.vosk_model)
            else:
                asr_holder["asr"] = WhisperASR(args.whisper_model, device)
        return asr_holder["asr"]

    ctx = {"detector": SoundDetector(device), "embedder": embedder, "registry": registry,
           "diarizer": build_diarizer(args, embedder, device), "get_asr": get_asr}
    totals: dict[str, int] = {}
    try:
        for i, path in enumerate(files, 1):
            rel_name = path.relative_to(src).as_posix()
            st = path.stat()
            stamp = f"{st.st_size}:{int(st.st_mtime)}"
            if writer.is_done(rel_name, stamp) and not args.redo:
                continue
            t0 = time.time()
            try:
                stats = process_file(path, rel_name, ctx, args, writer, totals, marks.get(path.name))
            except Exception as e:
                log(f"[{i}/{len(files)}] {rel_name}: failed ({e})")
                totals["failed_files"] = totals.get("failed_files", 0) + 1
                continue
            for k, v in stats.items():
                if isinstance(v, int):
                    totals[k] = totals.get(k, 0) + v
            writer.mark_done(rel_name, stamp)
            log(f"[{i}/{len(files)}] {rel_name} ({stats.get('minutes', 0)} min): {stats['laughs']} laughs, "
                f"{stats['kept']} kept, {stats['neutral']} neutral | strongest laughter score "
                f"{stats.get('peak_laugh', 0):.2f} (threshold {args.threshold}), "
                f"{stats.get('seconds_over_0.1', 0)}s scoring over 0.1 ({time.time() - t0:.0f}s)")
    finally:
        writer.close()
        registry.save()
    log(f"Done. Totals: {totals}")
    log(f"Dataset: {writer.laugh_n} laughing + {writer.neutral_n} neutral clips in {out}")
    for sid, e in sorted(registry.meta.items()):
        if e.get("clips"):
            log(f"  {sid}{' (' + e['name'] + ')' if e.get('name') else ''}: {e['laugh_clips']} laughing clips, "
                f"{e['clips']} total, {e['seconds']:.0f}s, in {len(e['files'])} file(s)")


if __name__ == "__main__":
    main()
