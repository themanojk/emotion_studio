"""Historical imports verify bytes and preserve tenant ownership without inference."""

import hashlib
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import select

from emotion_clips.db import session_scope
from emotion_clips.db.models import Tenant, VoiceCheckpoint, VoiceTrainingJob
from emotion_clips.db.repo import get_tenant
from emotion_clips.services import training_history as history
from test_training import seed_data


def blob(metadata, corrupt=False):
    header = json.dumps({"__metadata__": metadata}).encode()
    data = len(header).to_bytes(8, "little") + header
    value = Mock(name="checkpoint")
    value.name = "GPU_POC/training/indicf5-pilot/old/checkpoints/voice/update-1.safetensors"
    value.size = len(data)
    value.generation = 1
    value.metadata = {"sha256": "bad" if corrupt else hashlib.sha256(data).hexdigest()}
    value.download_as_bytes.return_value = data
    return value


def test_reject_corrupt_historical_weights():
    with pytest.raises(ValueError, match="integrity"):
        history._verified(blob({}, corrupt=True))


def test_import_is_verified_idempotent_and_owned(url, tmp_path, monkeypatch):
    body, ids = seed_data(url)
    folder = tmp_path / "outputs/indicf5-pilot"
    folder.mkdir(parents=True)
    prefix = "GPU_POC/training/indicf5-pilot/old"
    spec = {
        "bucket": "voice-emotion",
        "output_prefix": prefix,
        "manifest": {
            "samples": [
                {
                    "clip_id": "clip-1",
                    "speaker_id": "voice-test",
                    "duration_ms": 6000,
                    "sha256": "1" * 64,
                    "text": "Verified",
                    "gcs_object": "audio/1.wav",
                }
            ]
        },
    }
    (folder / "job-spec.json").write_text(json.dumps(spec))
    (folder / "launch.json").write_text(json.dumps({"status": "completed"}))
    monkeypatch.setattr(
        history, "get_settings", lambda: SimpleNamespace(home=tmp_path, gcs_bucket="voice-emotion")
    )
    bucket = Mock()
    bucket.list_blobs.return_value = [blob({"speaker_id": "voice-test", "steps": "1"})]
    bucket.blob.return_value.exists.return_value = False
    storage = Mock()
    storage.client.bucket.return_value = bucket
    monkeypatch.setattr(history, "RemoteStorage", lambda: storage)
    with session_scope(url) as s:
        tenant = get_tenant(s)
        assert history.register_history(s, tenant) == {"historical_jobs": 1, "verified_checkpoints": 1}
        assert history.register_history(s, tenant) == {"historical_jobs": 0, "verified_checkpoints": 0}
        checkpoint = s.scalar(select(VoiceCheckpoint))
        assert checkpoint.receipt["verified"] and checkpoint.optimizer_uri is None
        job = s.scalar(select(VoiceTrainingJob))
        assert job.spec["source_ids"] == body["source_ids"][:1]
        assert job.spec["records"][0]["database_clip_id"] == ids[0]
        assert job.status == "completed"
        other = s.scalar(select(Tenant).where(Tenant.id != tenant.id))
        assert history.register_history(s, other)["historical_jobs"] == 0
