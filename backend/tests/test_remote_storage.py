import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from google.api_core.exceptions import NotFound, PreconditionFailed

from emotion_clips.core.remote_contract import ObjectRef
from emotion_clips.core.remote_storage import RemoteStorage


class Blob:
    def __init__(self, objects, name, generation):
        self.objects, self.name, self.generation = objects, name, generation
        self.metadata = None

    def reload(self, **kwargs):
        if self.name not in self.objects:
            raise NotFound("missing")
        data, meta, generation = self.objects[self.name]
        if self.generation is not None and self.generation != generation:
            raise NotFound("generation gone")
        self.size, self.metadata, self.generation = len(data), meta, generation

    def upload_from_string(self, data, if_generation_match, **kwargs):
        old = self.objects.get(self.name)
        if (old[2] if old else 0) != if_generation_match:
            raise PreconditionFailed("changed")
        self.generation = (old[2] if old else 0) + 1
        self.objects[self.name] = (data, self.metadata, self.generation)

    def upload_from_filename(self, path, **kwargs):
        self.upload_from_string(Path(path).read_bytes(), **kwargs)

    def download_as_bytes(self, if_generation_match, **kwargs):
        data, _, generation = self.objects[self.name]
        if if_generation_match != generation:
            raise PreconditionFailed("changed")
        return data

    def download_to_filename(self, path, **kwargs):
        Path(path).write_bytes(self.download_as_bytes(**kwargs))


@pytest.fixture
def storage():
    objects = {}
    client = SimpleNamespace(
        bucket=lambda name: SimpleNamespace(
            blob=lambda name, generation=None: Blob(objects, name, generation)
        )
    )
    return RemoteStorage(client), objects


def test_immutable_writes_verify_and_reuse(storage, tmp_path):
    store, _ = storage
    uri = "gs://voice-emotion/GPU_POC/test/file.json"
    first = store.put_json(uri, {"test": 1})
    assert store.put_json(uri, {"test": 1}) == first
    with pytest.raises(ValueError):
        store.put_json(uri, {"test": 2})
    dest = tmp_path / "download.json"
    store.download(first, dest)
    assert json.loads(dest.read_bytes()) == {"test": 1}
    file = tmp_path / "audio.wav"
    file.write_bytes(b"synthetic")
    artifact = store.put_file("gs://voice-emotion/GPU_POC/test/audio.wav", file, "audio/wav")
    assert artifact.sha256 == hashlib.sha256(b"synthetic").hexdigest()


def test_only_output_prefix_can_be_written(storage):
    store, _ = storage
    for uri in ["gs://voice-emotion/audio/overwrite.mp3", "gs://other/GPU_POC/test.json"]:
        with pytest.raises(ValueError):
            store.put_json(uri, {})


def test_mutable_progress_and_missing_checkpoint(storage):
    store, _ = storage
    uri = "gs://voice-emotion/GPU_POC/job/progress.json"
    assert store.read_json(uri) is None
    store.put_json(uri, {"done": 1}, mutable=True)
    store.put_json(uri, {"done": 2}, mutable=True)
    assert store.read_json(uri) == {"done": 2}


def test_source_generation_is_pinned_and_corrupt_download_rejected(storage, tmp_path):
    store, objects = storage
    objects["audio/a #1.mp3"] = (b"old", {}, 1)
    pinned = store.pin("gs://voice-emotion/audio/a #1.mp3")
    assert pinned.generation == 1
    objects["audio/a #1.mp3"] = (b"new", {}, 2)
    with pytest.raises(PreconditionFailed):
        store.download(pinned, tmp_path / "source")
    wrong = ObjectRef(uri=pinned.uri, generation=2, size_bytes=10)
    with pytest.raises(ValueError):
        store.download(wrong, tmp_path / "source")
    assert not (tmp_path / "source.part").exists()


def test_checkpoint_inventory_is_one_scoped_listing(storage):
    store, _ = storage
    calls = []

    def listing(bucket, prefix):
        calls.append((bucket, prefix))
        return [
            SimpleNamespace(name=prefix + "one/record.json"),
            SimpleNamespace(name=prefix + "one/one.wav"),
        ]

    store.client.list_blobs = listing
    assert store.record_uris("gs://voice-emotion/GPU_POC/job/clips/") == {
        "gs://voice-emotion/GPU_POC/job/clips/one/record.json"
    }
    assert calls == [("voice-emotion", "GPU_POC/job/clips/")]
    with pytest.raises(ValueError):
        store.record_uris("gs://voice-emotion/audio/")


def test_recording_list_is_scoped_and_excludes_non_media(storage, monkeypatch):
    from emotion_clips.core.settings import get_settings

    store, _ = storage
    calls = []

    def listing(bucket, prefix, max_results):
        calls.append((bucket, prefix, max_results))
        return [
            SimpleNamespace(name="audio/a.mp3", size=10, generation=2),
            SimpleNamespace(name="audio/notes.json", size=10, generation=3),
        ]

    store.client.list_blobs = listing
    assert store.recordings() == [
        {"uri": "gs://voice-emotion/audio/a.mp3", "file_name": "a.mp3", "size_bytes": 10, "generation": 2}
    ]
    assert calls == [("voice-emotion", "audio/", 500)]
    monkeypatch.setenv("EMOTION_CLIPS_REMOTE_RECORDING_PREFIX", "GPU_POC/")
    get_settings.cache_clear()
    with pytest.raises(ValueError, match="separate"):
        store.recordings()
