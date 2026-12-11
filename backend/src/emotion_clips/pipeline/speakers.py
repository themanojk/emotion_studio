"""Who speaks when, and who is who: diarization, voice fingerprints, moment ownership."""

from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path

import numpy as np

from .audio import slug

logger = logging.getLogger(__name__)


EMB_SR = 16000


DEFAULT_DIAR_MODEL = "pyannote/speaker-diarization-community-1"


class SpeakerEmbedder:
    """ECAPA voice fingerprints (speechbrain/spkrec-ecapa-voxceleb, Apache-2.0)."""

    def __init__(self, device: str):
        try:
            from speechbrain.inference.speaker import EncoderClassifier
        except ImportError:  # speechbrain < 1.0
            from speechbrain.pretrained import EncoderClassifier
        self.model = EncoderClassifier.from_hparams(
            source="speechbrain/spkrec-ecapa-voxceleb",
            savedir=str(Path.home() / ".cache" / "laugh-speakers" / "ecapa"),
            run_opts={"device": "cuda" if device == "cuda" else "cpu"},
        )

    def embed_many(self, segs: list[np.ndarray]) -> np.ndarray:
        import torch

        length = max(len(s) for s in segs)
        batch = np.zeros((len(segs), length), dtype=np.float32)
        rel = []
        for i, s in enumerate(segs):
            batch[i, : len(s)] = s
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
        entry = self.meta.setdefault(
            sid, {"name": name, "files": [], "clips": 0, "laugh_clips": 0, "seconds": 0.0, "weight": 0.0}
        )
        entry["name"] = name
        entry["enrolled_from"] = source
        entry["weight"] = max(entry.get("weight", 0.0), 30.0)
        return sid

    def assign(self, vec: np.ndarray, seconds: float, source: str) -> tuple[str, float]:
        sid, sim = self.best(vec)
        if sid is None or sim < self.threshold:
            sid, sim = self._new_id(), 1.0
            self.emb[sid] = vec
            self.meta[sid] = {
                "name": None,
                "files": [],
                "clips": 0,
                "laugh_clips": 0,
                "seconds": 0.0,
                "weight": 0.0,
            }
        else:  # move the centroid towards the new evidence
            w = self.meta[sid].get("weight", 1.0)
            c = self.emb[sid] * w + vec * seconds
            self.emb[sid] = c / (np.linalg.norm(c) + 1e-9)
        entry = self.meta[sid]
        entry["weight"] = entry.get("weight", 0.0) + seconds
        if source not in entry["files"]:
            entry["files"].append(source)
        return sid, sim

    def count_clip(self, sid: str, seconds: float, laughing: bool) -> None:
        e = self.meta.setdefault(
            sid, {"name": None, "files": [], "clips": 0, "laugh_clips": 0, "seconds": 0.0, "weight": 0.0}
        )
        e["clips"] += 1
        e["laugh_clips"] += int(laughing)
        e["seconds"] = round(e["seconds"] + seconds, 2)

    def name(self, sid: str) -> str | None:
        return (self.meta.get(sid) or {}).get("name")

    def save(self) -> None:
        self.meta_path.write_text(json.dumps(self.meta, ensure_ascii=False, indent=1), encoding="utf-8")
        if self.emb:
            np.savez(self.emb_path, **self.emb)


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
    reports_progress = True  # accepts progress=(step, done, total)

    def __init__(self, model: str, token: str | None, device: str):
        import torch
        from pyannote.audio import Pipeline

        try:
            pipe = Pipeline.from_pretrained(model, token=token)
        except TypeError:  # pyannote.audio 3.x
            pipe = Pipeline.from_pretrained(model, use_auth_token=token)
        if pipe is None:
            raise RuntimeError(f"Could not load {model}: accept its terms on Hugging Face and set HF_TOKEN")
        if device == "cuda":
            pipe.to(torch.device("cuda"))
        elif torch.backends.mps.is_available():
            # the Mac GPU (pick_device says "cpu" there, for the other models): ~15x faster than
            # the CPU for pyannote here, 5 min of audio in 13-20 s
            pipe.to(torch.device("mps"))
        self.pipe = pipe

    def __call__(self, y16: np.ndarray, **kw) -> list[tuple[float, float, str]]:
        import torch

        kw = {k: v for k, v in kw.items() if v}
        if "progress" in kw:  # progress(step, done, total) from pyannote's hook
            progress = kw.pop("progress")

            def hook(step: str, _artifact: object, file: object = None, total: int | None = None,
                     completed: int | None = None) -> None:  # fmt: skip
                if total and completed is not None:
                    progress(step, completed, total)

            kw["hook"] = hook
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
        rms = np.array([float(np.sqrt(np.mean(y16[s : s + W] ** 2))) for s in starts])
        gate = max(0.005, 0.3 * float(np.percentile(rms, 90)))
        keep = [i for i, r in enumerate(rms) if r >= gate]
        if len(keep) < 2:
            return [(starts[i] / EMB_SR, (starts[i] + W) / EMB_SR, "S0") for i in keep]
        embs = []
        for k in range(0, len(keep), 64):
            embs.append(self.embedder.embed_many([y16[starts[i] : starts[i] + W] for i in keep[k : k + 64]]))
        E = np.concatenate(embs)
        from sklearn.cluster import AgglomerativeClustering

        params = dict(linkage="average")
        if num_speakers:
            params["n_clusters"] = int(num_speakers)
        else:
            params.update(n_clusters=None, distance_threshold=1.0 - self.threshold)
        try:
            labels = AgglomerativeClustering(metric="cosine", **params).fit_predict(E)
        except TypeError:  # older scikit-learn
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
    spans = sorted(
        (max(t0, t["start"]), min(t1, t["end"]))
        for t in turns
        if t["speaker"] != owner and t["end"] > t0 and t["start"] < t1
    )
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
        else:  # laugh in a pause: most likely whoever just spoke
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


def diarization_pct(step: str, done: int, steps: int) -> int:
    """pyannote's progress within one piece of audio, as a share: finding speech (segmentation)
    is about the first 30%, the voice embeddings the rest; later steps are quick."""
    frac = done / max(1, steps)
    if step == "segmentation":
        return round(30 * frac)
    if step == "embeddings":
        return 30 + round(69 * frac)
    return 99


def diarize_around(
    y16: np.ndarray, total: float, laughs: list[dict], ctx: dict, args
) -> list[tuple[float, float, str]]:
    """Speaker turns, but only where they matter.
    --num-speakers 1: no diarization at all (the whole file is one voice).
    Otherwise only --diar-context seconds around each laugh are analysed (or the whole file
    when those windows cover most of it / --diarize-all is set). Each window's speakers are
    matched by voice afterwards, so ids stay consistent across windows and files."""
    if args.num_speakers == 1:
        logger.info("step: diarization skipped (1 speaker)")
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
        part = f"step: diarization part {i}/{len(wins)}"
        mins = f"{(b - a) / 60:.1f} min"
        logger.info(f"{part}: 0% of {mins}")
        seg = y16[int(a * EMB_SR) : int(b * EMB_SR)]
        if getattr(ctx["diarizer"], "reports_progress", False):
            shown = [0]

            def progress(step: str, done: int, steps: int, part: str = part, mins: str = mins) -> None:
                pct = diarization_pct(step, done, steps)
                if pct > shown[0]:  # each whole percent once
                    shown[0] = pct
                    logger.info(f"{part}: {pct}% of {mins}")

            kw["progress"] = progress
        for s0, s1, lab in ctx["diarizer"](seg, **kw):
            raw.append((a + s0, a + s1, f"W{i}_{lab}"))
    return raw


def hf_token(args) -> str | None:
    """--hf-token, then the settings (which read the repo's .env), then $HF_TOKEN. The token is
    always passed explicitly, so a different account saved by `hf auth login` is never used when
    one is configured. Logs where it came from, never the value."""
    from ..core.settings import get_settings

    for source, token in (
        ("--hf-token", getattr(args, "hf_token", None)),
        ("settings (.env)", get_settings().hf_token),
        ("HF_TOKEN environment variable", os.environ.get("HF_TOKEN")),
    ):
        if token:
            logger.debug(f"Hugging Face token from {source}")
            return token
    logger.debug("No Hugging Face token configured; huggingface_hub may use a saved login")
    return None


def build_diarizer(args, embedder, device):
    token = hf_token(args)
    if args.diarizer in ("auto", "pyannote"):
        try:
            d = PyannoteDiarizer(args.diarization_model, token, device)
            logger.info(f"Diarizer: pyannote ({args.diarization_model})")
            return d
        except Exception as e:
            if args.diarizer == "pyannote":
                raise SystemExit(f"pyannote could not load: {e}")
            logger.warning(
                f"pyannote not available ({str(e).splitlines()[0][:120]}) - using the built-in lite diarizer"
            )
    logger.info("Diarizer: lite (ECAPA + clustering)")
    return LiteDiarizer(embedder, args.speaker_threshold)
