"""CPU synthetic tensors prove cursor and optimizer recovery match uninterrupted training."""

import hashlib
import json
import shutil
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

import torch
from safetensors.torch import load_file

import batch_training
from training_contract import training_binding
from test_original_training import SmallFlowModel


class BatchTests(unittest.TestCase):
    def test_interrupted_resume_matches_uninterrupted_final_weights(self):
        self.assert_recovery(False)

    def test_shared_model_resume_keeps_both_speakers_and_exact_weights(self):
        self.assert_recovery(True)

    def assert_recovery(self, shared):
        rows = [
            {
                "audio": f"clip-{i:06d}.wav",
                "clip_id": str(i),
                "speaker_id": "voice-two" if shared and i % 2 else "voice",
                "split": "train",
                "sha256": hashlib.sha256(str(i).encode()).hexdigest(),
                "text": "synthetic",
                "duration_ms": 5000,
            }
            for i in range(32)
        ]
        from contracts import REVISION

        config = {
            "epochs": 1,
            "batch_size": 4,
            "checkpoint_every": 2,
            "learning_rate": 1e-4,
            "warmup_updates": 3,
            "weight_decay": 0.01,
            "seed": 7934,
        }
        spec = {
            "manifest": {"revision": REVISION, "samples": rows},
            "training": {"optimizer": config},
            "reference_clip_id": "0",
            "sample_texts": ["a", "b", "c"],
            "implementation_sha256": "a" * 64,
        }
        if shared:
            spec["manifest"]["shared_model"] = True
            spec["speaker_references"] = [
                {"speaker_id": "voice", "clip_id": "0", "speaker_name": "First"},
                {"speaker_id": "voice-two", "clip_id": "1", "speaker_name": "Second"},
            ]
        spec["binding"] = training_binding(spec)
        receipts = []

        def factory():
            torch.manual_seed(12)
            return SimpleNamespace(cfm=SmallFlowModel(), vocoder=Mock())

        def commit(cloud, adapter, state, binding, update, epoch, batch, loss):
            value = {
                "schema": 1,
                "binding": binding,
                "update": update,
                "epoch": epoch,
                "batch": batch,
                "loss": loss,
            }
            for key, p in [("adapter", adapter), ("optimizer", state)]:
                value[key] = {
                    "path": p.relative_to(cloud.root).as_posix(),
                    "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
                    "size_bytes": p.stat().st_size,
                }
            receipts.append(value)
            if cloud.spec.get("test_interrupt") and update == 4:
                raise RuntimeError("synthetic preemption")
            return value

        def cloud(root, value):
            (root / "data").mkdir(parents=True)
            return SimpleNamespace(
                root=root,
                spec=value,
                progress=Mock(),
                publish=Mock(),
                prepare_data=Mock(),
            )

        with (
            TemporaryDirectory() as folder,
            patch("batch_training.torch.cuda.is_available", return_value=True),
            patch("batch_training.torch.cuda.is_bf16_supported", return_value=True),
            patch("batch_training.gpu_model", side_effect=factory),
            patch(
                "batch_training.batch_pair", return_value=(torch.ones(1, 4), [], None)
            ),
            patch("batch_training.generate_samples", return_value=[]),
            patch("batch_training.commit", side_effect=commit),
        ):
            root = Path(folder)
            first = cloud(root / "full", dict(spec))
            batch_training.run(first)
            from safetensors import safe_open
            with safe_open(first.root / "checkpoints/update-00000008.safetensors", framework="pt") as handle:
                if shared:
                    self.assertEqual(json.loads(handle.metadata()["speaker_ids"]), ["voice", "voice-two"])
                else:
                    self.assertEqual(handle.metadata()["speaker_id"], "voice")
            interrupted = cloud(root / "interrupted", {**spec, "test_interrupt": True})
            with self.assertRaisesRegex(RuntimeError, "synthetic preemption"):
                batch_training.run(interrupted)
            receipt = receipts[-1]
            self.assertEqual(receipt["update"], 4)
            resumed = cloud(
                root / "resumed",
                {**spec, "resume": {"prefix": "source", "receipt": receipt}},
            )

            def restore_files(bucket, prefix, receipt, binding, directory):
                directory.mkdir(parents=True)
                paths = {}
                for key in ("adapter", "optimizer"):
                    source = interrupted.root / receipt[key]["path"]
                    target = directory / source.name
                    shutil.copy2(source, target)
                    paths[key] = target
                return paths

            resumed.bucket = Mock()
            with patch("batch_training.fetch_verified_pair", side_effect=restore_files):
                batch_training.run(resumed)
            expected = load_file(
                str(first.root / "checkpoints/update-00000008.safetensors")
            )
            actual = load_file(
                str(resumed.root / "checkpoints/update-00000008.safetensors")
            )
            for key in expected:
                self.assertTrue(torch.equal(expected[key], actual[key]), key)
            final = json.loads((resumed.root / "result.json").read_text())
            self.assertEqual(final["updates"], 8)
            self.assertEqual(final["status"], "completed")
            self.assertEqual([r["update"] for r in final["checkpoints"]], [6, 8])

    def test_shared_reference_validation_rejects_missing_or_wrong_speaker(self):
        spec = {"manifest": {"samples": [
            {"clip_id": "a", "speaker_id": "one"},
            {"clip_id": "b", "speaker_id": "two"},
        ]}, "reference_clip_id": "a"}
        with self.assertRaisesRegex(ValueError, "Every speaker"):
            batch_training.reference_groups(spec)
        spec["speaker_references"] = [{"speaker_id": "two", "clip_id": "a"}]
        with self.assertRaisesRegex(ValueError, "does not match"):
            batch_training.reference_groups(spec)

    def test_incompatible_fingerprint_fails_before_model_load(self):
        from contracts import REVISION

        row = {
            "audio": "one.wav",
            "clip_id": "one",
            "speaker_id": "voice",
            "split": "train",
            "sha256": "a" * 64,
            "text": "text",
            "duration_ms": 1000,
        }
        spec = {
            "manifest": {"revision": REVISION, "samples": [row]},
            "training": {
                "optimizer": {
                    "epochs": 1,
                    "batch_size": 4,
                    "checkpoint_every": 2,
                    "seed": 7934,
                    "learning_rate": 1e-4,
                    "warmup_updates": 30,
                    "weight_decay": 0.01,
                }
            },
            "implementation_sha256": "a" * 64,
            "binding": "wrong",
        }
        with patch("batch_training.gpu_model") as model:
            with self.assertRaises(ValueError):
                batch_training.run(SimpleNamespace(spec=spec))
            model.assert_not_called()


if __name__ == "__main__":
    unittest.main()
