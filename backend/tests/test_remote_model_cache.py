import io
import zipfile
from types import SimpleNamespace

import pytest

from emotion_clips.core import remote_model_cache as cache


class Response(io.BytesIO):
    status = 200

    def __init__(self, data, status=200, headers=None):
        super().__init__(data)
        self.status = status
        self.headers = headers or {"Content-Length": str(len(data))}


def archive(name="vosk-model-test"):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as zipped:
        zipped.writestr(name + "/am/final.mdl", b"test model")
        zipped.writestr(name + "/conf/model.conf", b"test config")
    return data.getvalue()


@pytest.fixture
def configured(tmp_path, monkeypatch):
    monkeypatch.setattr(
        cache,
        "get_settings",
        lambda: SimpleNamespace(
            remote_model_cache=tmp_path,
            remote_vosk_cache_manifest=None,
            remote_vosk_download_base="https://example.test/models",
        ),
    )
    return tmp_path


def test_cache_download_extract_then_reuse_without_network(configured, monkeypatch):
    data = archive()
    monkeypatch.setattr(cache.urllib.request, "urlopen", lambda *a, **k: Response(data))
    steps = []
    target = cache.cached_model("vosk-model-test", lambda step, *a, **k: steps.append(step))
    assert (target / "am/final.mdl").read_bytes() == b"test model"
    assert "Extracting transcription model" in steps
    monkeypatch.setattr(cache.urllib.request, "urlopen", lambda *a, **k: pytest.fail("cache missed"))
    assert cache.cached_model("vosk-model-test", lambda *a, **k: None) == target


def test_partial_download_resumes(configured, monkeypatch):
    data = archive()
    (configured / "vosk-model-test.zip.part").write_bytes(data[:15])

    def opened(request, **kw):
        assert request.headers["Range"] == "bytes=15-"
        return Response(
            data[15:],
            206,
            {"Content-Length": str(len(data) - 15), "Content-Range": f"bytes 15-{len(data) - 1}/{len(data)}"},
        )

    monkeypatch.setattr(cache.urllib.request, "urlopen", opened)
    cache.cached_model("vosk-model-test", lambda *a, **k: None)
    assert (configured / "vosk-model-test.zip").read_bytes() == data


def test_ignored_range_restarts_instead_of_appending(configured, monkeypatch):
    (configured / "vosk-model-test.zip.part").write_bytes(b"old data")
    monkeypatch.setattr(cache.urllib.request, "urlopen", lambda *a, **k: Response(archive()))
    cache.cached_model("vosk-model-test", lambda *a, **k: None)
    assert (configured / "vosk-model-test.ready.json").exists()


def test_bad_archive_never_becomes_ready(configured, monkeypatch):
    monkeypatch.setattr(cache.urllib.request, "urlopen", lambda *a, **k: Response(b"bad zip"))
    with pytest.raises(zipfile.BadZipFile):
        cache.cached_model("vosk-model-test", lambda *a, **k: None)
    assert not (configured / "vosk-model-test.ready.json").exists()


def test_gcs_manifest_supplies_archive_without_public_download(configured, monkeypatch):
    import hashlib

    settings = SimpleNamespace(
        remote_model_cache=configured, remote_vosk_cache_manifest="gs://bucket/cache/manifest.json"
    )
    monkeypatch.setattr(cache, "get_settings", lambda: settings)
    data = archive()
    artifact = {
        "uri": "gs://bucket/cache/model.zip",
        "generation": 1,
        "size_bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }
    downloads = []

    class Store:
        def check_output(self, uri):
            pass

        def read_json(self, uri):
            return {"model": "vosk-model-test", "archive": artifact}

        def verify(self, value):
            assert value.sha256 == artifact["sha256"]

        def download(self, value, target):
            downloads.append(target)
            target.write_bytes(data)

    monkeypatch.setattr(cache, "RemoteStorage", Store)
    monkeypatch.setattr(cache.urllib.request, "urlopen", lambda *a, **k: pytest.fail("public download"))
    target = cache.cached_model("vosk-model-test", lambda *a, **k: None)
    cache.cached_model("vosk-model-test", lambda *a, **k: None)
    assert len(downloads) == 1
    assert (target / "am/final.mdl").exists()


def test_gcs_cache_rejects_corrupt_download(configured, monkeypatch):
    settings = SimpleNamespace(
        remote_model_cache=configured, remote_vosk_cache_manifest="gs://bucket/cache/manifest.json"
    )
    monkeypatch.setattr(cache, "get_settings", lambda: settings)

    class Store:
        def check_output(self, uri):
            pass

        def read_json(self, uri):
            return {
                "model": "vosk-model-test",
                "archive": {
                    "uri": "gs://bucket/cache/model.zip",
                    "generation": 1,
                    "size_bytes": 3,
                    "sha256": "a" * 64,
                },
            }

        def verify(self, artifact):
            pass

        def download(self, artifact, target):
            target.write_bytes(b"bad")

    monkeypatch.setattr(cache, "RemoteStorage", Store)
    with pytest.raises(ValueError, match="checksum"):
        cache.cached_model("vosk-model-test", lambda *a, **k: None)
    assert not list(configured.rglob("cache-ready.json"))
