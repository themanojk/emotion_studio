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


def test_cutters_use_independent_readers_and_preserve_exact_samples(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    pcm = tmp_path / "pcm.wav"
    samples = np.arange(64000, dtype=np.int16)
    sf.write(pcm, samples, 16000, subtype="PCM_16")
    spans = [Interval(start_ms=i * 500, end_ms=i * 500 + 1000) for i in range(6)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [
            pool.submit(stages._cut_clip, pcm, span, tmp_path / f"{i}.wav") for i, span in enumerate(spans)
        ]
        for future in futures:
            future.result()
    for i, span in enumerate(spans):
        actual, rate = sf.read(tmp_path / f"{i}.wav", dtype="int16")
        assert rate == 16000
        np.testing.assert_array_equal(actual, samples[span.start_ms * 16 : span.end_ms * 16])
    with pytest.raises(ValueError, match="exceeds"):
        stages._cut_clip(pcm, Interval(start_ms=3900, end_ms=4100), tmp_path / "invalid.wav")


def test_transcription_overlaps_eight_bounded_uploads(stage_fixture, tmp_path, monkeypatch):
    import threading
    import time

    spec, store, source = stage_fixture
    spec.options.min_clip_ms = 100
    spec.options.cpu_workers = 4
    monkeypatch.setattr(get_settings(), "remote_upload_workers", 8)
    spans = [Interval(start_ms=i * 200, end_ms=i * 200 + 100, speaker="A") for i in range(20)]
    analysis = Analysis(
        job_id=spec.job_id,
        source=spec.source,
        source_sha256=source.sha256,
        duration_ms=4000,
        turns=[],
        single_speaker=spans,
        events=[],
        versions={},
    )
    artifact = store.put_json(spec.output_uri + "/gpu/analysis.json", analysis.model_dump())
    uri = spec.output_uri + "/gpu/done.json"
    store.put_json(
        uri,
        {"job_id": spec.job_id, "stage": "gpu", "artifacts": [artifact.model_dump()], "elapsed_seconds": 1},
    )
    monkeypatch.setattr(stages, "ProcessPoolExecutor", lambda **kw: ThreadPoolExecutor(max_workers=4))
    monkeypatch.setattr(stages, "_transcribe_clip", lambda path: {"text": "test", "words": []})
    original = stages._persist_clip
    lock = threading.Lock()
    barrier = threading.Barrier(8)
    active = peak = calls = 0

    def delayed(*args):
        nonlocal active, peak, calls
        with lock:
            active += 1
            calls += 1
            number = calls
            peak = max(peak, active)
        try:
            if number <= 8:
                barrier.wait(timeout=5)
            time.sleep(0.01)
            return original(*args)
        finally:
            with lock:
                active -= 1

    monkeypatch.setattr(stages, "_persist_clip", delayed)
    reporter = stages.Reporter(store, spec.output_uri + "/cpu")
    stages.transcribe(spec, store, tmp_path, reporter, uri)
    assert peak == 8
    assert calls == 20
    progress = store.read_json(reporter.root + "/progress.json")
    assert progress["completed_clips"] == 20
    assert progress["active_uploads"] == 0


def test_failed_upload_retains_local_audio_and_no_checkpoint(stage_fixture, tmp_path, monkeypatch):
    spec, store, source = stage_fixture
    analysis = Analysis(
        job_id=spec.job_id,
        source=spec.source,
        source_sha256=source.sha256,
        duration_ms=4000,
        turns=[],
        single_speaker=[],
        events=[],
        versions={},
    )
    path = tmp_path / "clip.wav"
    path.write_bytes(b"synthetic")

    def fail(*args, **kwargs):
        raise RuntimeError("upload failed")

    monkeypatch.setattr(store, "put_json", fail)
    with pytest.raises(RuntimeError, match="upload failed"):
        stages._persist_clip(
            store, spec, analysis, (Interval(start_ms=0, end_ms=1000), "test", path), {"text": "x"}
        )
    assert path.exists()
    assert not any(uri.endswith("record.json") for uri in store.objects)


def test_shared_batch_runs_recordings_sequentially_and_reuses_completed_attempts(stage_fixture, monkeypatch):
    from emotion_clips.core.remote_contract import RecordingSpec

    spec, store, _ = stage_fixture
    first = spec.model_copy(deep=True)
    second = spec.model_copy(deep=True)
    second.job_id = "b" * 32
    second.output_uri += "-second"
    parent = spec.model_copy(deep=True)
    parent.job_id = "c" * 32
    parent.output_uri += "-batch"
    parent.recordings = [
        RecordingSpec.model_validate(child.model_dump(exclude={"recordings"})) for child in [first, second]
    ]
    for child in [first, second]:
        store.put_json(child.output_uri + "/spec.json", child.model_dump())
    store.put_json(parent.output_uri + "/spec.json", parent.model_dump())
    monkeypatch.setattr(stages, "RemoteStorage", lambda: store)
    # The production type check must still recognize only the real storage implementation.
    # Patch validation to its ordinary single-store semantics for this in-memory adapter.
    original_validate = stages.validate_result
    real_storage = __import__("emotion_clips.core.remote_storage", fromlist=["RemoteStorage"]).RemoteStorage

    def validate(*args):
        factory = stages.RemoteStorage
        stages.RemoteStorage = real_storage
        try:
            return original_validate(*args)
        finally:
            stages.RemoteStorage = factory

    monkeypatch.setattr(stages, "validate_result", validate)
    calls = []

    def analyze(child, storage, folder, reporter):
        calls.append(("gpu", child.job_id))
        reporter.report("Analyzing recording", 1, 1, "recordings", force=True)
        return [storage.put_json(reporter.root + "/analysis.json", {"job_id": child.job_id})]

    def transcribe(child, storage, folder, reporter, gpu_uri):
        assert storage.read_json(gpu_uri)["job_id"] == child.job_id
        calls.append(("cpu", child.job_id))
        return [storage.put_json(reporter.root + "/clips.json", {"clips": []})]

    monkeypatch.setattr(stages, "analyze", analyze)
    monkeypatch.setattr(stages, "transcribe", transcribe)
    stages.run_stage(parent.output_uri + "/spec.json", "gpu", 1)
    stages.run_stage(parent.output_uri + "/spec.json", "gpu", 2)
    assert calls == [("gpu", first.job_id), ("gpu", second.job_id)]
    stages.run_stage(
        parent.output_uri + "/spec.json", "cpu", 1, parent.output_uri + "/gpu/attempt-2/done.json"
    )
    assert calls[-2:] == [("cpu", first.job_id), ("cpu", second.job_id)]
    assert store.read_json(parent.output_uri + "/cpu/attempt-1/done.json")


def test_batch_failure_never_publishes_completion(stage_fixture, monkeypatch):
    from emotion_clips.core.remote_contract import RecordingSpec

    spec, store, _ = stage_fixture
    parent = spec.model_copy(deep=True)
    parent.job_id = "c" * 32
    parent.output_uri += "-batch"
    parent.recordings = [RecordingSpec.model_validate(spec.model_dump(exclude={"recordings"}))]
    store.put_json(spec.output_uri + "/spec.json", spec.model_dump())
    store.put_json(parent.output_uri + "/spec.json", parent.model_dump())
    monkeypatch.setattr(stages, "RemoteStorage", lambda: store)

    def broken(*args):
        raise ValueError("test failure")

    monkeypatch.setattr(stages, "analyze", broken)
    with pytest.raises(ValueError, match="test failure"):
        stages.run_stage(parent.output_uri + "/spec.json", "gpu", 1)
    assert store.read_json(parent.output_uri + "/gpu/attempt-1/error.json")["error_type"] == "ValueError"
    assert store.read_json(parent.output_uri + "/gpu/attempt-1/done.json") is None
