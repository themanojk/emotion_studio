"""Matched evaluation settings and invalid-output checks without model execution."""

import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch
import numpy as np
import torch
import batch_training
import training_inference


class InferenceTests(unittest.TestCase):
    def test_matched_samples_use_natural_timing_and_keep_reference(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "reference.wav"
            source.write_bytes(b"original")
            prepared = root / "prepared.wav"

            def prepare(*args, **kwargs):
                prepared.write_bytes(b"temporary")
                return str(prepared), "verified transcript"

            official = SimpleNamespace(
                preprocess_ref_audio_text=Mock(side_effect=prepare),
                infer_process=Mock(
                    return_value=(
                        np.ones(24000 * 11, dtype=np.float32) * 0.1,
                        24000,
                        None,
                    )
                ),
            )
            model = SimpleNamespace(cfm=Mock(), vocoder=Mock())
            reference = {
                "audio": "reference.wav",
                "text": "verified transcript",
                "sha256": "a" * 64,
            }
            with (
                patch.dict(sys.modules, {"official_infer": official}),
                patch.object(
                    training_inference,
                    "playback_audio",
                    side_effect=lambda a, official: a,
                ),
            ):
                before = training_inference.generate_samples(
                    model,
                    root,
                    "before",
                    "voice",
                    [reference] * 3,
                    ["one", "two", "three"],
                    "base",
                    Mock(),
                    Mock(),
                )
                after = training_inference.generate_samples(
                    model,
                    root,
                    "after",
                    "voice",
                    [reference] * 3,
                    ["one", "two", "three"],
                    "adapter",
                    Mock(),
                    Mock(),
                )
            self.assertEqual([r["seed"] for r in before], [r["seed"] for r in after])
            self.assertEqual(
                [r["sha256"] for r in before], [r["sha256"] for r in after]
            )
            self.assertEqual(len(before + after), 6)
            self.assertTrue(source.exists())
            self.assertFalse(prepared.exists())
            for call in official.infer_process.call_args_list:
                self.assertIsNone(call.kwargs["fix_duration"])
                self.assertEqual(call.kwargs["nfe_step"], 32)
            self.assertEqual(before[0]["duration_seconds"], 11)

    def test_invalid_or_short_generated_audio_is_rejected(self):
        for audio, rate in [
            (np.ones(24000), 24000),
            (np.array([float("nan")]), 24000),
            (np.ones(24000 * 11), 16000),
        ]:
            with (
                self.subTest(rate=rate, length=len(audio)),
                TemporaryDirectory() as directory,
            ):
                root = Path(directory)
                prepared = root / "temp.wav"
                prepared.touch()
                official = SimpleNamespace(
                    preprocess_ref_audio_text=Mock(
                        return_value=(str(prepared), "text")
                    ),
                    infer_process=Mock(return_value=(audio, rate, None)),
                )
                with (
                    patch.dict(sys.modules, {"official_infer": official}),
                    patch.object(
                        training_inference,
                        "playback_audio",
                        side_effect=lambda a, official: a,
                    ),
                    self.assertRaises(ValueError),
                ):
                    training_inference.generate_samples(
                        SimpleNamespace(cfm=Mock(), vocoder=Mock()),
                        root,
                        "after",
                        "voice",
                        [{"audio": "ref.wav", "text": "text", "sha256": "a" * 64}],
                        ["text"],
                        "digest",
                        Mock(),
                        Mock(),
                    )
                self.assertFalse(prepared.exists())

    def test_optimizer_rejects_missing_wrong_step_shape_and_nonfinite(self):
        param = torch.nn.Parameter(torch.ones(2))
        optimizer = torch.optim.AdamW([param])
        for state in [
            {},
            {
                "step": torch.tensor(2.0),
                "exp_avg": torch.zeros(2),
                "exp_avg_sq": torch.zeros(2),
            },
            {
                "step": torch.tensor(1.0),
                "exp_avg": torch.zeros(3),
                "exp_avg_sq": torch.zeros(2),
            },
            {
                "step": torch.tensor(1.0),
                "exp_avg": torch.full((2,), float("nan")),
                "exp_avg_sq": torch.zeros(2),
            },
        ]:
            optimizer.state[param] = state
            with self.assertRaises(ValueError):
                batch_training.finite_optimizer(optimizer, 1)
        optimizer.state[param] = {
            "step": torch.tensor(1.0),
            "exp_avg": torch.zeros(2),
            "exp_avg_sq": torch.zeros(2),
        }
        batch_training.finite_optimizer(optimizer, 1)


if __name__ == "__main__":
    unittest.main()
