"""Prepare and recover a synthetic export using an in-memory storage provider."""

import hashlib
import io
import json
import unittest
import wave
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

import training_cli as cli
from training_contract import training_binding
from training_io import prepare_archives
from test_training_reliability import Bucket
from checkpoint_store import commit


class CliTests(unittest.TestCase):
    def dataset(self, bucket):
        stream = io.BytesIO()
        with wave.open(stream, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(24000)
            wav.writeframes(
                (np.sin(np.arange(24000) * 0.1) * 5000).astype("<i2").tobytes()
            )
        audio = stream.getvalue()
        bucket.data["export/audio/one.wav"] = audio
        record = {
            "clip_id": "one",
            "display_number": "5-1",
            "speaker": {"speaker_id": "speaker"},
            "audio": {
                "path": "audio/one.wav",
                "duration_seconds": 1,
                "sha256": hashlib.sha256(audio).hexdigest(),
            },
            "transcript": {"verbatim_text": "synthetic text", "words": []},
            "rights": {"status": "approved"},
            "review": {"training_eligible": True},
        }
        bucket.data["export/manifest.jsonl"] = json.dumps(record).encode()

    def test_prepare_archive_restore_and_resume_without_allocating(self):
        bucket = Bucket()
        self.dataset(bucket)
        provider = Mock()
        provider.get.return_value = None
        with (
            TemporaryDirectory() as directory,
            patch.object(cli, "OUTPUT", Path(directory)),
            patch.object(cli, "RunPod", return_value=provider),
            patch.object(cli, "client") as client,
            patch.object(cli, "bundle", return_value=b"verified-source"),
        ):
            root = Path(directory)
            client.return_value.bucket.return_value = bucket
            prompts = root / "texts.json"
            prompts.write_text(
                json.dumps(["one sentence", "second sentence", "third sentence"])
            )
            args = SimpleNamespace(
                package="gs://voice-emotion/export",
                speaker="speaker",
                reference="5-1",
                samples=prompts,
                epochs=1,
                batch_size=4,
                checkpoint_every=100,
            )
            cli.prepare(args)
            plan = json.loads((root / "launch.json").read_text())
            spec = json.loads((root / "job-spec.json").read_text())
            self.assertEqual(plan["status"], "prepared")
            self.assertEqual(plan["clips"], 1)
            self.assertEqual(spec["reference_clip_id"], "one")
            self.assertEqual(spec["binding"], training_binding(spec))
            self.assertEqual(spec["image"], cli.DEFAULT_IMAGE)
            provider.create.assert_not_called()
            with self.assertRaises(ValueError):
                cli.assert_idle()
            worker = root / "worker"
            worker.mkdir()
            cloud = SimpleNamespace(
                root=worker, spec=spec, bucket=bucket, progress=Mock()
            )
            prepare_archives(cloud)
            self.assertTrue((worker / "data/clip-000000.wav").is_file())
            self.assertFalse(list((worker / "input-archives").glob("*.tar")))
            checkpoint_dir = worker / "checkpoints"
            checkpoint_dir.mkdir()
            a = checkpoint_dir / "update-00000001.safetensors"
            b = checkpoint_dir / "update-00000001.state.pt"
            a.write_bytes(b"adapter")
            b.write_bytes(b"optimizer")
            cloud.publish = lambda path: bucket.data.__setitem__(
                spec["output_prefix"] + "/" + path.relative_to(worker).as_posix(),
                path.read_bytes(),
            )
            commit(cloud, a, b, spec["binding"], 1, 1, 1, 0.5)
            plan.update(
                status="failed", ended_at="2026-12-11T00:00:00+00:00", pod_id="gone"
            )
            (root / "launch.json").write_text(json.dumps(plan))
            cli.resume(
                SimpleNamespace(run="gs://voice-emotion/" + spec["output_prefix"])
            )
            resumed = json.loads((root / "job-spec.json").read_text())
            self.assertEqual(resumed["resume"]["receipt"]["update"], 1)
            self.assertNotEqual(resumed["output_prefix"], spec["output_prefix"])
            self.assertEqual(resumed["binding"], spec["binding"])
            self.assertEqual(resumed["image"], spec["image"])
            self.assertTrue(
                (root / "attempts" / plan["name"] / "job-spec.json").is_file()
            )
            provider.create.assert_not_called()

    def test_archive_inventory_and_size_mismatch_fail(self):
        from training_contract import validate_manifest
        from test_training_reliability import spec, CONFIG

        value = spec()
        value["input_prefix"] = "input"
        value["dataset_summary"] = validate_manifest(value["manifest"], CONFIG)
        value["input_archives"] = [{"files": ["wrong.wav"]}]
        with TemporaryDirectory() as directory:
            cloud = SimpleNamespace(
                root=Path(directory), spec=value, bucket=Bucket(), progress=Mock()
            )
            with self.assertRaises(ValueError):
                prepare_archives(cloud)
            value["input_archives"] = [
                {
                    "files": ["clip-000000.wav"],
                    "gcs_object": "input/part.tar",
                    "generation": 1,
                    "size_bytes": 1,
                    "sha256": "a" * 64,
                }
            ]
            cloud.bucket.data["input/part.tar"] = b"wrong length"
            with self.assertRaises(ValueError):
                prepare_archives(cloud)

    def test_launch_is_only_called_by_explicit_launch_command(self):
        with (
            patch("sys.argv", ["training_cli", "launch", "--gpu", "NVIDIA A40"]),
            patch.object(cli, "launch") as launch,
        ):
            cli.main()
            launch.assert_called_once_with("NVIDIA A40")

    def test_resume_rejects_legacy_or_changed_training_implementation(self):
        bucket = Bucket()
        prefix = "GPU_POC/training/indicf5-pilot/job"
        with (
            patch.object(cli, "assert_idle", return_value=None),
            patch.object(cli, "client") as client,
        ):
            client.return_value.bucket.return_value = bucket
            bucket.data[prefix + "/job-spec.json"] = json.dumps(
                {"training": {"mode": "iterative"}}
            ).encode()
            with self.assertRaises(ValueError):
                cli.resume(SimpleNamespace(run="gs://voice-emotion/" + prefix))
            bucket.data[prefix + "/job-spec.json"] = json.dumps(
                {
                    "training": {"mode": "finite_training"},
                    "implementation_sha256": "wrong",
                }
            ).encode()
            with self.assertRaises(ValueError):
                cli.resume(SimpleNamespace(run="gs://voice-emotion/" + prefix))


if __name__ == "__main__":
    unittest.main()


class AppSharedPreparationTests(unittest.TestCase):
    def test_preparation_preserves_speaker_ids_and_references_without_launch(self):
        import app_bridge
        from unittest.mock import Mock, patch
        rows = []
        for i, speaker in enumerate(["one", "two"]):
            rows.append({"database_clip_id": i + 1, "audio_uri": f"gs://voice-emotion/audio/{i}.wav",
                         "record": {"clip_id": str(i), "speaker": {"speaker_id": speaker},
                         "transcript": {"verbatim_text": "Verified text"},
                         "audio": {"sha256": str(i) * 64, "duration_seconds": 6},
                         "rights": {"status": "approved"}, "review": {"training_eligible": True}}})
        bucket = Mock()
        blob = bucket.blob.return_value
        blob.generation = 1
        blob.name = "audio/test.wav"
        value = {"job_id": "job", "tenant_id": 1, "records": rows,
                 "shared_model": True, "speaker_key": "shared", "speaker_name": "Shared model",
                 "reference_uid": "0", "sample_texts": ["a", "b", "c"], "recording_names": ["recording"],
                 "speaker_references": [
                    {"speaker_key": speaker, "speaker_name": speaker, "reference_uid": str(i)}
                    for i, speaker in enumerate(["one", "two"])]}
        with TemporaryDirectory() as directory, patch.object(app_bridge.control, "OUTPUT", Path(directory)), \
             patch.object(app_bridge.control, "BUCKET", "voice-emotion"), \
             patch.object(app_bridge.control, "client") as client, \
             patch.object(app_bridge.cli, "pack_inputs", return_value=[]), \
             patch.object(app_bridge.cli, "implementation_digest", return_value="a" * 64), \
             patch.object(app_bridge.cli, "publish_plan") as publish:
            client.return_value.bucket.return_value = bucket
            app_bridge.prepare(value)
            spec = publish.call_args.args[0]
            self.assertEqual([r["speaker_id"] for r in spec["manifest"]["samples"]], ["one", "two"])
            self.assertEqual(spec["dataset_summary"]["speaker_ids"], ["one", "two"])
            self.assertEqual(len(spec["speaker_references"]), 2)
