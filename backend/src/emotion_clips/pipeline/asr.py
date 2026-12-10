"""Transcription: Vosk Hindi (default, word timings + confidences) or faster-whisper."""

from __future__ import annotations

import json
import logging
import math
from pathlib import Path

import numpy as np

from .audio import resample

logger = logging.getLogger(__name__)

LANGUAGE: str | None = "hi"  # whisper language; set by the CLI (None = auto-detect)


ASR_SR = 16000


class Transcriber:
    def __init__(self, model_name: str, device: str):
        from faster_whisper import WhisperModel

        compute_type = "float16" if device == "cuda" else "int8"
        logger.info(f"Loading faster-whisper '{model_name}' on {device} ({compute_type})")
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
            resample(y, sr, ASR_SR),
            language=LANGUAGE,
            word_timestamps=True,
            beam_size=5,
            condition_on_previous_text=False,
        )
        out, lp, dur = [], 0.0, 0.0
        for seg in segments:
            d = max(0.01, float(seg.end - seg.start))
            lp += float(seg.avg_logprob) * d
            dur += d
            for w in seg.words or []:
                text = w.word.strip()
                if text:
                    out.append(
                        {
                            "start": round(float(w.start), 2),
                            "end": round(float(w.end), 2),
                            "word": text,
                            "probability": round(float(w.probability), 4),
                        }
                    )
        self.last_logprob = lp / dur if dur else -9.0
        return out


class VoskASR:
    """Vosk/Kaldi offline recognizer (Apache-2.0). Default: the big Hindi model."""

    name = "vosk"

    def __init__(self, model: str):
        from vosk import Model, SetLogLevel

        SetLogLevel(-1)
        path = Path(model).expanduser()
        logger.info(f"Loading Vosk model {model} (first run downloads it to ~/.cache/vosk)")
        self.model = Model(str(path)) if path.exists() else Model(model_name=model)
        self.last_confidence = 0.0

    def hindi_prob(self, y: np.ndarray, sr: int) -> None:
        return None  # Vosk has no language identification; the Hindi model only writes Hindi

    def words(self, y: np.ndarray, sr: int) -> list[dict]:
        from vosk import KaldiRecognizer

        rec = KaldiRecognizer(self.model, ASR_SR)
        rec.SetWords(True)
        pcm = (np.clip(resample(y, sr, ASR_SR), -1.0, 1.0) * 32767).astype("<i2").tobytes()
        results = []
        for i in range(0, len(pcm), 8000):  # 0.25 s chunks
            if rec.AcceptWaveform(pcm[i : i + 8000]):
                results.append(json.loads(rec.Result()))
        results.append(json.loads(rec.FinalResult()))
        out, confs = [], []
        for r in results:
            for w in r.get("result", []):
                text = str(w.get("word", "")).strip()
                if text and text not in ("[unk]", "<unk>"):
                    conf = float(w.get("conf", 1.0))
                    out.append(
                        {
                            "start": round(float(w["start"]), 2),
                            "end": round(float(w["end"]), 2),
                            "word": text,
                            "probability": round(conf, 4),
                        }
                    )
                    confs.append(conf)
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
