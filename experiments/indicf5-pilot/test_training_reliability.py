"""Cloud storage, archive and launch checks without paid compute or model execution."""

import hashlib
import io
import json
import tarfile
import unittest
import wave
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from google.api_core.exceptions import NotFound, PreconditionFailed

from checkpoint_store import commit, discover
from training_contract import parse_gcs, training_binding, validate_manifest
from training_io import check_audio, unpack
from training_cli import export_rows
from contracts import REVISION
from worker_watchdog import wait_for_worker
import control


CONFIG = {
    "epochs": 1,
    "batch_size": 4,
    "checkpoint_every": 100,
    "seed": 7934,
    "warmup_updates": 30,
    "learning_rate": 1e-4,
    "weight_decay": 0.01,
}


class Blob:
    def __init__(self, bucket, name):
        self.bucket = bucket
        self.name = name
        self.generation = 1
        self.metadata = {}

    def reload(self, **kwargs):
        if self.name not in self.bucket.data:
            raise NotFound("missing")
        self.size = len(self.bucket.data[self.name])

    def download_as_bytes(self, **kwargs):
        if self.name not in self.bucket.data:
            raise NotFound("missing")
        return self.bucket.data[self.name]

    def download_to_filename(self, path, **kwargs):
        Path(path).write_bytes(self.download_as_bytes())

    def upload_from_filename(self, path, **kwargs):
        return self.upload_from_string(Path(path).read_bytes(), **kwargs)

    def upload_from_string(self, data, **kwargs):
        if kwargs.get("if_generation_match") == 0 and self.name in self.bucket.data:
            raise PreconditionFailed("exists")
        self.bucket.data[self.name] = data.encode() if isinstance(data, str) else data


class Bucket:
    def __init__(self):
        self.data = {}
        self.blobs = {}

    def blob(self, name, **kwargs):
        if name not in self.blobs:
            self.blobs[name] = Blob(self, name)
        return self.blobs[name]

    def list_blobs(self, prefix):
        values = [self.blob(k) for k in self.data if k.startswith(prefix)]
        for blob in values:
            blob.reload()
        return values


def row(index=0):
    return {
        "audio": f"clip-{index:06d}.wav",
        "clip_id": f"id-{index}",
        "sha256": hashlib.sha256(str(index).encode()).hexdigest(),
        "speaker_id": "one",
        "text": "sample text",
        "duration_ms": 5000,
        "split": "train",
    }


def spec(rows=None):
    return {
        "manifest": {"revision": REVISION, "samples": rows or [row()]},
        "training": {"optimizer": dict(CONFIG)},
        "implementation_sha256": "a" * 64,
    }


class ReliabilityTests(unittest.TestCase):
    def test_fifteen_hours_have_no_pilot_clip_limit(self):
        value = spec([row(i) for i in range(10800)])
        summary = validate_manifest(value["manifest"], CONFIG)
        self.assertEqual(summary["audio_seconds"], 15 * 3600)
        self.assertEqual(summary["total_updates"], 2700)
        self.assertLess(summary["disk_required_bytes"], 40 * 1024**3)

    def test_wrong_speaker_duplicate_and_config_fail(self):
        value = spec([row(), row(1)])
        value["manifest"]["samples"][1]["speaker_id"] = "other"
        with self.assertRaises(ValueError):
            validate_manifest(value["manifest"], CONFIG)
        value = spec([row(), row()])
        with self.assertRaises(ValueError):
            validate_manifest(value["manifest"], CONFIG)
        with self.assertRaises(ValueError):
            validate_manifest(spec()["manifest"], {**CONFIG, "epochs": 0})
        with self.assertRaises(ValueError):
            validate_manifest(spec()["manifest"], {**CONFIG, "batch_size": True})

    def test_shared_model_keeps_distinct_speakers_and_binds_scope(self):
        value = spec([row(), row(1)])
        value["manifest"]["samples"][1]["speaker_id"] = "other"
        value["manifest"]["shared_model"] = True
        summary = validate_manifest(value["manifest"], CONFIG)
        self.assertEqual(summary["speaker_ids"], ["one", "other"])
        self.assertEqual(summary["clips"], 2)
        binding = training_binding(value)
        value["manifest"]["samples"][1]["speaker_id"] = "one"
        self.assertNotEqual(training_binding(value), binding)

    def test_resume_binding_rejects_changed_data_optimizer_and_code(self):
        original = spec()
        binding = training_binding(original)
        for changed in [spec(), spec(), spec()]:
            changed["attempt"] = "new"
            self.assertEqual(training_binding(changed), binding)
        changed = spec()
        changed["manifest"]["samples"][0]["text"] = "different"
        self.assertNotEqual(training_binding(changed), binding)
        changed = spec()
        changed["training"]["optimizer"]["learning_rate"] = 2e-4
        self.assertNotEqual(training_binding(changed), binding)
        changed = spec()
        changed["implementation_sha256"] = "b" * 64
        self.assertNotEqual(training_binding(changed), binding)

    def test_gcs_path_rejects_signed_urls_and_traversal(self):
        self.assertEqual(
            parse_gcs("gs://voice-emotion/data folder"),
            ("voice-emotion", "data folder"),
        )
        for uri in [
            "https://host/signed",
            "gs://voice-emotion/a/../b",
            "gs://voice-emotion/",
        ]:
            with self.assertRaises(ValueError):
                parse_gcs(uri)

    def make_cloud(self, root, bucket):
        def publish(path):
            bucket.data["job/" + path.relative_to(root).as_posix()] = path.read_bytes()

        return SimpleNamespace(
            root=root,
            spec={"output_prefix": "job"},
            bucket=bucket,
            publish=Mock(side_effect=publish),
        )

    def write_pair(self, root, update):
        (root / "checkpoints").mkdir(exist_ok=True)
        adapter = root / "checkpoints" / f"update-{update:08d}.safetensors"
        adapter.write_bytes(f"weights{update}".encode())
        state = adapter.with_suffix(".state.pt")
        state.write_bytes(f"optimizer{update}".encode())
        return adapter, state

    def test_receipt_is_last_and_resume_falls_back_from_corrupted_newer_pair(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            bucket = Bucket()
            cloud = self.make_cloud(root, bucket)
            for update in [100, 200]:
                a, b = self.write_pair(root, update)
                commit(cloud, a, b, "binding", update, 1, update, 0.5)
            published = [x.args[0].name for x in cloud.publish.call_args_list]
            self.assertEqual(
                published[:3],
                [
                    "update-00000100.safetensors",
                    "update-00000100.state.pt",
                    "update-00000100.json",
                ],
            )
            bucket.data["job/checkpoints/update-00000200.state.pt"] = b"corrupt"
            receipt, rejected = discover(bucket, "job", "binding")
            self.assertEqual(receipt["update"], 100)
            self.assertEqual(rejected, [200])
            with self.assertRaises(ValueError):
                discover(bucket, "job", "different-data")

    def test_readback_failure_never_commits_receipt_or_pointer(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            bucket = Bucket()
            cloud = self.make_cloud(root, bucket)
            a, b = self.write_pair(root, 100)
            with patch.object(
                Blob,
                "download_to_filename",
                side_effect=lambda path, **_: Path(path).write_bytes(b"bad"),
            ):
                with self.assertRaises(ValueError):
                    commit(cloud, a, b, "binding", 100, 1, 100, 0.5)
            self.assertNotIn("job/latest-checkpoint.json", bucket.data)
            self.assertFalse(any(k.endswith(".json") for k in bucket.data))

    def test_checkpoint_pointer_cannot_regress(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            bucket = Bucket()
            cloud = self.make_cloud(root, bucket)
            a, b = self.write_pair(root, 200)
            commit(cloud, a, b, "binding", 200, 1, 200, 0.5)
            a, b = self.write_pair(root, 100)
            with self.assertRaises(ValueError):
                commit(cloud, a, b, "binding", 100, 1, 100, 0.5)
            self.assertEqual(
                json.loads(bucket.data["job/latest-checkpoint.json"])["update"], 200
            )

    def test_audio_archive_rejects_extra_missing_symlink_and_changed_audio(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            audio = root / "clip.wav"
            with wave.open(str(audio), "wb") as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(24000)
                wav.writeframes(
                    (np.sin(np.arange(24000) * 0.1) * 5000).astype("<i2").tobytes()
                )
            record = {
                **row(),
                "audio": "clip.wav",
                "duration_ms": 1000,
                "sha256": hashlib.sha256(audio.read_bytes()).hexdigest(),
            }
            check_audio(audio, record)
            good = root / "good.tar"
            with tarfile.open(good, "w") as tar:
                tar.add(audio, arcname="clip.wav")
            out = root / "out"
            out.mkdir()
            unpack(good, out, [record])
            self.assertEqual((out / "clip.wav").read_bytes(), audio.read_bytes())
            for name, kind in [
                ("extra", None),
                ("link", tarfile.SYMTYPE),
                ("missing", None),
            ]:
                archive = root / (name + ".tar")
                with tarfile.open(archive, "w") as tar:
                    if name != "missing":
                        info = tarfile.TarInfo(
                            "../escape.wav" if name == "extra" else "clip.wav"
                        )
                        if kind:
                            info.type = kind
                            info.linkname = "/tmp/elsewhere"
                        tar.addfile(info, io.BytesIO())
                out = root / name
                out.mkdir()
                with self.assertRaises(ValueError):
                    unpack(archive, out, [record])
            with self.assertRaises(ValueError):
                check_audio(audio, {**record, "sha256": "0" * 64})

    def test_export_rejects_ineligible_selected_audio(self):
        record = {
            "speaker": {"speaker_id": "one"},
            "rights": {"status": "approved"},
            "review": {"training_eligible": False},
        }
        with self.assertRaises(ValueError):
            export_rows([record], "one", "prefix", {})
        self.assertEqual(export_rows([record], "other", "prefix", {}), [])

    def test_watchdog_kills_only_after_no_progress(self):
        with TemporaryDirectory() as directory:
            process = Mock()
            process.poll.return_value = None
            clock = Mock(side_effect=[0, 31])
            sleep = Mock()
            with self.assertRaises(TimeoutError):
                wait_for_worker(
                    process, Path(directory) / "missing", 30, clock=clock, sleep=sleep
                )
            process.terminate.assert_called_once()
            sleep.assert_not_called()
            process = Mock()
            process.poll.return_value = 0
            process.returncode = 0
            self.assertEqual(
                wait_for_worker(
                    process,
                    Path(directory) / "missing",
                    30,
                    clock=lambda: 0,
                    sleep=sleep,
                ),
                0,
            )
            process.terminate.assert_not_called()

    def test_lock_blocks_duplicate_prepare_and_launch(self):
        with (
            TemporaryDirectory() as directory,
            patch.object(control, "OUTPUT", Path(directory)),
        ):
            with control.operation_lock():
                with self.assertRaises(ValueError):
                    with control.operation_lock():
                        pass
            with control.operation_lock():
                pass


if __name__ == "__main__":
    unittest.main()
