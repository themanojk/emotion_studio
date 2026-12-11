"""Application preparation/evaluation contracts without models or provider allocation."""

import hashlib
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import app_bridge as bridge
from test_training_cli import CliTests
from test_training_reliability import Bucket


class BridgeTests(unittest.TestCase):
    def test_selection_stages_only_reference_for_evaluation_and_no_launch(self):
        bucket = Bucket()
        CliTests().dataset(bucket)
        record = json.loads(bucket.data["export/manifest.jsonl"])
        request = {
            "job_id": "a" * 32,
            "tenant_id": 1,
            "speaker_key": "speaker",
            "speaker_name": "Test",
            "records": [
                {
                    "record": record,
                    "audio_uri": "gs://voice-emotion/export/audio/one.wav",
                    "database_clip_id": 1,
                },
                {
                    "record": record,
                    "audio_uri": "gs://voice-emotion/missing.wav",
                    "database_clip_id": 2,
                },
            ],
            "reference_clip_id": 1,
            "reference_uid": "one",
            "sample_texts": ["Hello"],
            "recording_names": ["one.mp3"],
            "evaluation_checkpoints": [{"id": "checkpoint"}],
            "environment": "local",
        }
        with (
            TemporaryDirectory() as temporary,
            patch.object(bridge.control, "OUTPUT", Path(temporary)),
            patch.object(bridge.control, "client") as client,
            patch.object(bridge.cli, "publish_plan") as publish,
            patch.object(bridge.control, "launch") as launch,
        ):
            client.return_value.bucket.return_value = bucket
            bridge.prepare(request)
            spec = publish.call_args.args[0]
            assert len(spec["manifest"]["samples"]) == 1
            assert spec["training"]["mode"] == "checkpoint_evaluation"
            assert spec["evaluation_device"] == "cpu"
            assert spec["reference_clip_id"] == "one"
            launch.assert_not_called()

    def test_unapproved_clip_blocks_preparation(self):
        bucket = Bucket()
        CliTests().dataset(bucket)
        record = json.loads(bucket.data["export/manifest.jsonl"])
        record["rights"]["status"] = "unknown"
        value = {
            "records": [
                {
                    "record": record,
                    "audio_uri": "gs://voice-emotion/export/audio/one.wav",
                }
            ]
        }
        with (
            TemporaryDirectory() as temporary,
            patch.object(bridge.control, "OUTPUT", Path(temporary)),
            patch.object(bridge.control, "client") as client,
            patch.object(bridge.cli, "publish_plan") as publish,
        ):
            client.return_value.bucket.return_value = bucket
            with self.assertRaisesRegex(ValueError, "eligible"):
                bridge.prepare(value)
            publish.assert_not_called()

    def test_failed_checkpoint_verification_never_enters_catalog(self):
        receipt = {"update": 1, "binding": {"test": "binding"}}
        with (
            TemporaryDirectory() as temporary,
            patch.object(bridge.control, "OUTPUT", Path(temporary)),
            patch.object(bridge.control, "client"),
            patch.object(
                bridge.control, "read_cloud", return_value={"checkpoints": [receipt]}
            ),
            patch(
                "checkpoint_store.fetch_verified_pair",
                side_effect=ValueError("corrupt"),
            ),
        ):
            root = Path(temporary)
            (root / "launch.json").write_text(json.dumps({"prefix": "GPU_POC/job"}))
            (root / "app-request.json").write_text(json.dumps({"environment": "cloud"}))
            with self.assertRaisesRegex(ValueError, "corrupt"):
                bridge.snapshot()
            assert not (root / "catalog-receipts.json").exists()


if __name__ == "__main__":
    unittest.main()
