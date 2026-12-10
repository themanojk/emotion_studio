import hashlib
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf

from emotion_clips.core.remote_contract import (
    Analysis,
    AnalysisOptions,
    Artifact,
    Interval,
    JobSpec,
    ObjectRef,
)
from emotion_clips.core.settings import get_settings
from emotion_clips.services import remote_stages as stages


class FileStore:
    def __init__(self):
        self.objects = {}

    def put_file(self, uri, path, content_type):
        data = path.read_bytes()
        artifact = Artifact(
            uri=uri, generation=1, size_bytes=len(data), sha256=hashlib.sha256(data).hexdigest()
        )
        if uri in self.objects:
            assert self.objects[uri][0] == data
        self.objects[uri] = data, artifact
        return artifact

    def put_json(self, uri, value, **kwargs):
        data = json.dumps(value).encode()
        artifact = Artifact(
            uri=uri, generation=1, size_bytes=len(data), sha256=hashlib.sha256(data).hexdigest()
        )
        self.objects[uri] = data, artifact
        return artifact

    def read_json(self, uri):
        return json.loads(self.objects[uri][0]) if uri in self.objects else None

    def record_uris(self, prefix):
        return {uri for uri in self.objects if uri.startswith(prefix) and uri.endswith("/record.json")}

    def download(self, ref, path):
        path.write_bytes(self.objects[ref.uri][0])

    def verify(self, artifact):
        assert self.objects[artifact.uri][1] == artifact


@pytest.fixture
def stage_fixture(tmp_path):
    source = tmp_path / "source.wav"
    sf.write(source, np.sin(np.arange(64000) * 0.05).astype(np.float32) * 0.1, 16000)
    store = FileStore()
    ref = store.put_file("gs://voice-emotion/audio/test.wav", source, "audio/wav")
    spec = JobSpec(
        job_id="a" * 32,
        tenant_id=1,
        project_id=1,
        source=ObjectRef(**ref.model_dump(exclude={"sha256"})),
        output_uri="gs://voice-emotion/GPU_POC/job",
        authorized_media=True,
        options=AnalysisOptions(
            diarization_model="test",
            vosk_model=str(tmp_path),
            categories_sha256=stages.digest_file(get_settings().categories_path),
        ),
    )
    return spec, store, ref


def test_cpu_cuts_transcribes_checkpoints_and_resumes(stage_fixture, tmp_path, monkeypatch):
    spec, store, source = stage_fixture
    analysis = Analysis(
        job_id=spec.job_id,
        source=spec.source,
        source_sha256=source.sha256,
        duration_ms=4000,
        turns=[],
        single_speaker=[Interval(start_ms=0, end_ms=2000, speaker="A")],
        events=[Interval(start_ms=3000, end_ms=4000, kind="laugh")],
        versions={},
    )
    artifact = store.put_json(spec.output_uri + "/gpu/analysis.json", analysis.model_dump())
    result_uri = spec.output_uri + "/gpu/done.json"
    store.put_json(
        result_uri,
        {"job_id": spec.job_id, "stage": "gpu", "artifacts": [artifact.model_dump()], "elapsed_seconds": 1},
    )
    monkeypatch.setitem(sys.modules, "vosk", SimpleNamespace(Model=lambda **kw: None))
    monkeypatch.setattr(stages, "ProcessPoolExecutor", lambda **kw: ThreadPoolExecutor(max_workers=2))
    calls = []
    original_read = store.read_json
    missing_clip_reads = []

    def read_existing_only(uri):
        if "/clips/" in uri and uri.endswith("/record.json") and uri not in store.objects:
            missing_clip_reads.append(uri)
        return original_read(uri)

    monkeypatch.setattr(store, "read_json", read_existing_only)

    def recognize(path):
        audio, rate = sf.read(path)
        assert rate == 16000 and 16000 <= len(audio) <= 32000
        calls.append(path)
        return {"text": "test", "words": [], "status": "automatic_unreviewed"}

    monkeypatch.setattr(stages, "_transcribe_clip", recognize)
    reporter = stages.Reporter(store, spec.output_uri + "/cpu")
    artifacts = stages.transcribe(spec, store, tmp_path, reporter, result_uri)
    records = store.read_json(next(a.uri for a in artifacts if a.uri.endswith("clips.json")))["clips"]
    assert len(calls) == 2 and len(records) == 2
    assert missing_clip_reads == []
    assert all(r["review_status"] == "draft" for r in records)
    assert {r["speaker"] for r in records} == {"A", None}
    stages.transcribe(spec, store, tmp_path, reporter, result_uri)
    assert len(calls) == 2  # no retranscription of persisted clips
    assert store.read_json(reporter.root + "/progress.json")["completed_clips"] == 2


def test_gpu_detects_events_outside_speech_and_keeps_overlap(stage_fixture, tmp_path, monkeypatch):
    spec, store, _ = stage_fixture
    from emotion_clips.core import categories
    from emotion_clips.pipeline import detect, speakers

    monkeypatch.setitem(
        sys.modules,
        "torch",
        SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: True, empty_cache=lambda: None)),
    )
    monkeypatch.setattr(
        speakers, "PyannoteDiarizer", lambda *args: lambda audio, **kw: [(0, 2, "A"), (1, 3, "B")]
    )
    monkeypatch.setattr(
        categories,
        "event_categories",
        lambda: [
            categories.Category(
                name="laugh", label="Laughter", family="event", detector="panns", classes=("Laughter",)
            )
        ],
    )

    class Detector:
        def frame_probs(self, audio, rate):
            scores = np.zeros(400)
            scores[320:380] = 0.9
            return {"laugh": scores}

    monkeypatch.setattr(detect, "SoundDetector", lambda *args: Detector())
    monkeypatch.setattr(stages.importlib.metadata, "version", lambda name: "test")
    artifacts = stages.analyze(spec, store, tmp_path, stages.Reporter(store, spec.output_uri + "/gpu"))
    result = Analysis.model_validate(store.read_json(artifacts[0].uri))
    assert len(result.single_speaker) == 2
    assert result.single_speaker[0].end_ms < 1000
    assert result.single_speaker[1].start_ms > 2000
    assert result.events[0].speaker is None
    assert result.events[0].start_ms >= 3000
    assert artifacts[1].uri.endswith("intervals.csv")


def test_stage_failure_writes_error_not_done(stage_fixture, monkeypatch):
    spec, store, _ = stage_fixture
    spec_uri = spec.output_uri + "/spec.json"
    store.put_json(spec_uri, spec.model_dump())
    monkeypatch.setattr(stages, "RemoteStorage", lambda: store)

    def fail(*args):
        raise RuntimeError("synthetic failure")

    monkeypatch.setattr(stages, "analyze", fail)
    with pytest.raises(RuntimeError):
        stages.run_stage(spec_uri, "gpu", 1)
    assert store.read_json(spec.output_uri + "/gpu/attempt-1/error.json")
    assert store.read_json(spec.output_uri + "/gpu/attempt-1/done.json") is None


def test_numpy_progress_counters_are_json_safe_and_steps_are_timed(monkeypatch):
    store = FileStore()
    clock = [100.0]
    monkeypatch.setattr(stages.time, "monotonic", lambda: clock[0])
    reporter = stages.Reporter(store, "gs://voice-emotion/GPU_POC/test")
    reporter.report("Loading speaker model", force=True)
    clock[0] += 3
    reporter.report(
        "Speaker analysis: segmentation", np.int64(32), np.int64(1694), "audio windows", force=True
    )
    progress = store.read_json(reporter.root + "/progress.json")
    assert progress["completed"] == 32
    assert progress["steps"][0]["status"] == "completed"
    assert progress["steps"][0]["elapsed_seconds"] == 3
    clock[0] += 8
    reporter.close("failed")
    progress = store.read_json(reporter.root + "/progress.json")
    assert progress["steps"][-1]["status"] == "failed"
    assert progress["steps"][-1]["elapsed_seconds"] == 8
