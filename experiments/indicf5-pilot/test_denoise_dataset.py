"""Synthetic audio regression checks; no real recordings, models or cloud compute."""

import copy
import contextlib
import io
import json
from unittest.mock import patch
from pathlib import Path
import tempfile
import unittest
import numpy as np
import soundfile as sf
from denoise_dataset import clean_clip, digest, validate_rows, run


class DenoiseTests(unittest.TestCase):
    def test_cleanup_preserves_source_frames_rate_and_headroom(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "source.wav"
            output = Path(folder) / "cleaned.wav"
            rng = np.random.default_rng(1)
            t = np.arange(48000) / 24000
            audio = 0.2 * np.sin(2 * np.pi * 220 * t) + rng.normal(0, 0.01, len(t))
            sf.write(source, audio, 24000, subtype="PCM_16")
            original_sha = digest(source)
            receipt = clean_clip(source, output, original_sha)
            self.assertEqual(digest(source), original_sha)
            self.assertEqual(sf.info(output).frames, 48000)
            self.assertEqual(sf.info(output).samplerate, 24000)
            self.assertLessEqual(receipt["peak"], 0.981)
            self.assertLess(abs(receipt["level_change_db"]), 0.1)
            self.assertNotEqual(receipt["output_sha256"], original_sha)
            with self.assertRaises(ValueError):
                clean_clip(source, output, original_sha)

    def test_checksum_mismatch_is_rejected_before_processing(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "source.wav"
            sf.write(source, np.ones(2400) * 0.1, 24000, subtype="PCM_16")
            with self.assertRaisesRegex(ValueError, "checksum"):
                clean_clip(source, Path(folder) / "cleaned.wav", "0" * 64)

    def test_paths_and_export_scope_are_checked(self):
        row = {
            "audio": "clip.wav",
            "speaker_id": "speaker",
            "sha256": "a" * 64,
            "gcs_object": "approved/audio/clip.wav",
            "generation": 1,
        }
        spec = {"input_prefix": "approved", "manifest": {"samples": [row]}}
        self.assertEqual(len(validate_rows(spec, "speaker")), 1)
        for update in [{"audio": "../clip.wav"}, {"gcs_object": "other/audio/clip.wav"}, {"generation": 0}]:
            invalid = copy.deepcopy(spec)
            invalid["manifest"]["samples"][0].update(update)
            with self.assertRaises(ValueError):
                validate_rows(invalid, "speaker")

    def test_resume_reuses_verified_derivatives_and_keeps_transcripts(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            output = root / "dataset"
            source = output / "originals" / "clip.wav"
            source.parent.mkdir(parents=True)
            t = np.arange(24000) / 24000
            sf.write(source, 0.2 * np.sin(2 * np.pi * 220 * t), 24000, subtype="PCM_16")
            row = {
                "audio": "clip.wav",
                "speaker_id": "speaker",
                "sha256": digest(source),
                "gcs_object": "approved/audio/clip.wav",
                "generation": 1,
                "clip_id": "clip",
                "duration_ms": 1000,
                "text": "unchanged transcript",
                "words": [{"start": 0, "end": 1}],
                "split": "train",
            }
            spec = root / "spec.json"
            spec.write_text(
                json.dumps(
                    {"bucket": "private-test", "input_prefix": "approved", "manifest": {"samples": [row]}}
                )
            )
            with contextlib.redirect_stdout(io.StringIO()):
                run(spec, output, "speaker", workers=1)
                with patch("denoise_dataset.clean_clip", side_effect=AssertionError("must reuse")):
                    run(spec, output, "speaker", workers=1)
            progress = json.loads((output / "progress.json").read_text())
            self.assertEqual(progress["status"], "completed")
            self.assertEqual(progress["reused"], 1)
            manifest = json.loads((output / "cleaned/manifest.json").read_text())
            cleaned = manifest["samples"][0]
            self.assertEqual(cleaned["text"], row["text"])
            self.assertEqual(cleaned["words"], row["words"])
            self.assertEqual(cleaned["source_audio"]["sha256"], row["sha256"])
            self.assertNotIn("gcs_object", cleaned)
            self.assertFalse((output / ".running.lock").exists())


if __name__ == "__main__":
    unittest.main()
