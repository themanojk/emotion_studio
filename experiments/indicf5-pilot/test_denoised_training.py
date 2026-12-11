"""No cloud or GPU: verify comparison isolation and immutable checkpoint use."""

import shutil
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
import torch

from denoised_training import compare, fetch_reference
from runner import digest
from trainer import install_adapters, save
from test_original_training import SmallFlowModel


class DenoisedComparisonTests(unittest.TestCase):
    def test_both_checkpoints_use_same_reference_texts_seeds_and_settings(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "data").mkdir()
            reference = root / "data/reference-evaluation.wav"
            reference.write_bytes(b"reference")
            model = SimpleNamespace(cfm=SmallFlowModel(), vocoder=Mock())
            parameters = install_adapters(model.cfm)
            old = root / "old.safetensors"
            new = root / "new.safetensors"
            save(old, parameters, {"dataset": "raw"}, 284)
            with torch.no_grad():
                for p in parameters.values():
                    p.add_(0.1)
            save(new, parameters, {"dataset": "cleaned"}, 284)
            old_sha, new_sha = digest(old), digest(new)
            blob = Mock()
            blob.download_to_filename.side_effect = lambda dest, **_: shutil.copyfile(
                old, dest
            )
            texts = ["first", "second", "third", "same sentence"]
            cloud = SimpleNamespace(
                root=root,
                spec={
                    "evaluation_reference": {
                        "audio": reference.name,
                        "text": "verified",
                        "sha256": digest(reference),
                    },
                    "comparison": {
                        "checkpoint_object": "original",
                        "checkpoint_sha256": old_sha,
                    },
                    "evaluation_texts": texts,
                },
                bucket=Mock(),
                progress=Mock(),
                publish=Mock(),
            )
            cloud.bucket.blob.return_value = blob
            prepared = root / "prepared.wav"
            prepared.write_bytes(b"prepared")
            infer = Mock(
                return_value=(np.ones(24000 * 11, dtype=np.float32) * 0.1, 24000, None)
            )
            official = SimpleNamespace(
                preprocess_ref_audio_text=Mock(
                    return_value=(str(prepared), "verified.")
                ),
                infer_process=infer,
            )
            with (
                patch.dict(sys.modules, {"official_infer": official}),
                patch(
                    "denoised_training.playback_audio",
                    side_effect=lambda audio, **_: audio,
                ),
            ):
                records = compare(cloud, model, parameters, {"dataset": "cleaned"}, new)
            self.assertEqual(len(records), 8)
            for first, second in zip(records[:4], records[4:]):
                for key in (
                    "seed",
                    "text",
                    "reference_sha256",
                    "sampling_steps",
                    "timing",
                ):
                    self.assertEqual(first[key], second[key])
                self.assertEqual(first["checkpoint_sha256"], old_sha)
                self.assertEqual(second["checkpoint_sha256"], new_sha)
                self.assertFalse(first["reference_cleaned"])
            for call in infer.call_args_list:
                self.assertEqual(call.args[0], str(prepared))
                self.assertEqual(call.kwargs["nfe_step"], 32)
                self.assertIsNone(call.kwargs["fix_duration"])
            self.assertEqual(digest(old), old_sha)
            self.assertEqual(digest(new), new_sha)
            self.assertFalse(prepared.exists())
            self.assertEqual(len(list((root / "samples").rglob("*.wav"))), 8)
            self.assertEqual(cloud.publish.call_count, 24)

    def test_reference_cannot_overwrite_a_training_clip(self):
        cloud = SimpleNamespace(
            root=Path("/unused"), spec={"input_prefix": "approved"}, bucket=Mock()
        )
        with self.assertRaises(ValueError):
            fetch_reference(cloud, {"audio": "clip-000696.wav"})
        cloud.bucket.blob.assert_not_called()

    def test_reference_cannot_download_outside_approved_dataset(self):
        cloud = SimpleNamespace(
            root=Path("/unused"), spec={"input_prefix": "approved"}, bucket=Mock()
        )
        with self.assertRaises(ValueError):
            fetch_reference(
                cloud,
                {
                    "audio": "reference-evaluation.wav",
                    "gcs_object": "elsewhere/file.wav",
                },
            )
        cloud.bucket.blob.assert_not_called()


if __name__ == "__main__":
    unittest.main()
