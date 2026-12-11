import io
import json
import tarfile

from emotion_clips.core import remote_bootstrap as bootstrap
from emotion_clips.core.settings import get_settings


def test_bundle_excludes_credentials_and_audio(tmp_path):
    (tmp_path / "backend/src").mkdir(parents=True)
    (tmp_path / "config").mkdir()
    (tmp_path / "backend/pyproject.toml").write_text("project")
    (tmp_path / "backend/uv.lock").write_text("locked")
    (tmp_path / "backend/src/worker.py").write_text("pass")
    (tmp_path / "config/categories.yaml").write_text("categories: {}")
    (tmp_path / ".env").write_text("SECRET=never-upload")
    (tmp_path / "audio.mp3").write_bytes(b"media")

    class Store:
        def put_file(self, uri, path, content_type):
            assert uri.startswith("gs://voice-emotion/GPU_POC/bootstrap/")
            with tarfile.open(fileobj=io.BytesIO(path.read_bytes())) as archive:
                assert sorted(archive.getnames()) == [
                    "backend/pyproject.toml",
                    "backend/src/worker.py",
                    "backend/uv.lock",
                    "config/categories.yaml",
                ]
            return "verified"

    assert bootstrap.bundle_worker(tmp_path, Store()) == "verified"


def test_direct_install_payload_uses_secret_references_and_exec_arguments(monkeypatch):
    for key, value in {
        "RUNPOD_BUNDLE_URI": "gs://voice-emotion/GPU_POC/bootstrap/test.tar.gz",
        "RUNPOD_BUNDLE_SHA256": "a" * 64,
        "RUNPOD_GCS_SECRET_NAME": "gcs",
        "RUNPOD_HF_SECRET_NAME": "hf",
    }.items():
        monkeypatch.setenv("EMOTION_CLIPS_" + key, value)
    get_settings.cache_clear()
    monkeypatch.setattr(
        bootstrap, "signed_url", lambda uri: "https://storage.googleapis.com/test?signature=test"
    )
    monkeypatch.setattr(bootstrap.RemoteStorage, "__init__", lambda self: None)
    monkeypatch.setattr(bootstrap.RemoteStorage, "progress_url", lambda self, uri: "https://example.test/put")
    command = [
        "python",
        "-m",
        "emotion_clips.worker.remote",
        "stage",
        "--spec",
        "gs://voice-emotion/GPU_POC/a #b/spec.json",
        "--attempt",
        "1",
    ]
    payload = bootstrap.bootstrap_payload(
        command, "gpu", "gs://voice-emotion/GPU_POC/a #b/gpu/attempt-1/bootstrap.json"
    )
    compile(payload["entrypoint"][2], "bootstrap", "exec")
    assert json.loads(payload["env"]["EMOTION_STAGE_ARGS"]) == command[3:]
    assert payload["env"]["EMOTION_CLIPS_REMOTE_ADC_JSON"] == "{{ RUNPOD_SECRET_gcs }}"
    assert payload["env"]["HF_TOKEN"] == "{{ RUNPOD_SECRET_hf }}"
    assert "HF_TOKEN" not in bootstrap.bootstrap_payload(command, "cpu", "gs://x/bootstrap.json")["env"]
    # a CPU machine that analyses too: both stages' packages, and the token the speaker model needs
    both = bootstrap.bootstrap_payload(command, "cpu", "gs://x/bootstrap.json", ["remote-cpu", "remote-gpu"])
    assert both["env"]["EMOTION_EXTRAS"] == "remote-cpu,remote-gpu"
    assert both["env"]["HF_TOKEN"] == "{{ RUNPOD_SECRET_hf }}"
    assert '"--extra", extra' in both["entrypoint"][2] and "EMOTION_EXTRAS" in both["entrypoint"][2]
