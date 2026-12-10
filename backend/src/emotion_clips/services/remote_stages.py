"""Disposable GPU/CPU stages. Only GCS credentials are needed; no database or RunPod key."""

from __future__ import annotations

import csv
import importlib.metadata
import json
import logging
import multiprocessing
import threading
import time
import traceback
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Literal

import soundfile as sf

from ..core.media import digest_file
from ..core.remote_contract import Analysis, Artifact, Interval, JobSpec, StageResult, clip_id
from ..core.remote_progress import Timeline
from ..core.remote_storage import RemoteStorage
from ..core.settings import get_settings
from ..pipeline.remote import annotate_event, decode_audio, plan_clips, single_speaker_intervals

logger = logging.getLogger(__name__)


class Reporter:
    """Publish real units, not an invented overall percentage."""

    def __init__(self, store: RemoteStorage, root: str) -> None:
        self.store, self.root = store, root
        self.started = time.monotonic()
        self.last_write = 0.0
        self.details: dict[str, Any] = {}
        self.timeline = Timeline()
        self.stopped = threading.Event()
        self.heartbeat: threading.Thread | None = None

    def start(self) -> None:
        """Keep model loading visible even when the model provides no progress callbacks."""

        def beat() -> None:
            while not self.stopped.wait(10):
                self.publish()

        self.heartbeat = threading.Thread(target=beat, daemon=True)
        self.heartbeat.start()

    def publish(self) -> None:
        """Serialize writes; transient telemetry failures must not discard model work."""
        with self.timeline.lock:
            try:
                self.store.put_json(f"{self.root}/progress.json", self.timeline.snapshot(), mutable=True)
            except Exception as exc:
                logger.warning("Progress checkpoint unavailable (%s)", type(exc).__name__)

    def close(self, status: str) -> None:
        """Stop heartbeats and persist the final step status."""
        self.stopped.set()
        if self.heartbeat:
            self.heartbeat.join(timeout=65)
        self.timeline.finish(status)
        self.publish()

    def report(
        self,
        step: str,
        completed: float | None = None,
        total: float | None = None,
        unit: str = "",
        *,
        force: bool = False,
        **details: Any,
    ) -> None:
        now = time.monotonic()
        changed = self.timeline.update(step, completed, total, unit, **details)
        if not force and not changed and now - self.last_write < 5:
            return
        self.publish()
        self.last_write = time.monotonic()


def read_artifact_json(store: RemoteStorage, artifact: Artifact, folder: Path) -> dict[str, Any]:
    """Check both the pinned generation and actual bytes before consuming a manifest."""
    path = folder / f"{artifact.sha256}.json"
    store.download(artifact, path)
    value: dict[str, Any] = json.loads(path.read_text())
    return value


def validate_result(
    store: RemoteStorage, value: dict[str, Any], spec: JobSpec, stage: Literal["gpu", "cpu"]
) -> StageResult:
    """Completion is valid only after all listed artifacts have been persisted."""
    result = StageResult.model_validate(value)
    if result.job_id != spec.job_id or result.stage != stage or not result.artifacts:
        raise ValueError("Stage result does not belong to this job")
    for artifact in result.artifacts:
        if not artifact.uri.startswith(spec.output_uri + "/"):
            raise ValueError("Artifact escaped its job output folder")
        store.verify(artifact)
    return result


def analyze(spec: JobSpec, store: RemoteStorage, folder: Path, reporter: Reporter) -> list[Artifact]:
    """Analyze the complete recording with ordinary overlap-aware speaker tracks and events."""
    import torch

    from ..core.categories import event_categories
    from ..pipeline.detect import SED_SR, SoundDetector, detect_laughs
    from ..pipeline.speakers import PyannoteDiarizer

    if not torch.cuda.is_available():
        raise RuntimeError("GPU stage requires CUDA; refusing silent CPU fallback")
    settings = get_settings()
    if digest_file(settings.categories_path) != spec.options.categories_sha256:
        raise ValueError("Container category configuration differs from the submitted job")
    reporter.report("Downloading source", force=True)
    source, pcm = folder / "source.media", folder / "analysis.wav"
    store.download(spec.source, source)
    source_sha256 = digest_file(source)
    reporter.report("Decoding audio", force=True)
    decode_audio(source, pcm, 16000)
    audio, rate = sf.read(pcm, dtype="float32")
    duration_ms = round(len(audio) * 1000 / rate)
    reporter.report("Loading speaker model", force=True, duration_ms=duration_ms)
    diarizer = PyannoteDiarizer(spec.options.diarization_model, settings.hf_token, "cuda")

    def hook(
        step_name: str,
        step_artifact: Any,
        file: Any = None,
        total: int | None = None,
        completed: int | None = None,
    ) -> None:
        # Segmentation iterates uniformly spaced overlapping audio windows. This is coverage
        # of that pass, not completed diarization; embedding/clustering have no audio-time mapping.
        coverage = (
            round(duration_ms * min(1.0, float(completed) / float(total)))
            if step_name == "segmentation" and completed is not None and total
            else None
        )
        reporter.report(
            f"Speaker analysis: {step_name}",
            completed,
            total,
            "audio windows" if step_name == "segmentation" else "model batches",
            duration_ms=duration_ms,
            analyzed_audio_ms=coverage,
        )

    raw = diarizer(audio, num_speakers=spec.options.num_speakers, hook=hook)
    turns = [
        Interval(
            start_ms=max(0, round(start * 1000)), end_ms=min(duration_ms, round(end * 1000)), speaker=label
        )
        for start, end, label in raw
        if min(duration_ms, round(end * 1000)) > max(0, round(start * 1000))
    ]
    # Release speaker inference memory before loading CNN14.
    del diarizer, audio
    torch.cuda.empty_cache()
    reporter.report("Loading event model", force=True, duration_ms=duration_ms)
    categories = event_categories()
    detector = SoundDetector("cuda", categories)
    event_pcm = folder / "events.wav"
    decode_audio(source, event_pcm, SED_SR)
    events: list[Interval] = []
    with sf.SoundFile(event_pcm) as stream:
        total_frames = len(stream)
        chunk_frames = 60 * SED_SR
        # One second of context across chunk boundaries; merge duplicated detections below.
        for offset in range(0, total_frames, chunk_frames):
            start = max(0, offset - SED_SR)
            stream.seek(start)
            chunk = stream.read(chunk_frames + offset - start, dtype="float32")
            scores = detector.frame_probs(chunk, SED_SR)
            for category in categories:
                for event in detect_laughs(
                    scores[category.name], category.threshold, category.min_length, 0.1
                ):
                    start_ms = max(0, round((start / SED_SR + event["start"]) * 1000))
                    end_ms = min(duration_ms, round((start / SED_SR + event["end"]) * 1000))
                    if end_ms > start_ms:
                        events.append(Interval(start_ms=start_ms, end_ms=end_ms, kind=category.name))
            reporter.report(
                "Detecting sound events",
                min(total_frames, offset + chunk_frames) / SED_SR,
                total_frames / SED_SR,
                "audio seconds",
                duration_ms=duration_ms,
                analyzed_audio_ms=round(min(total_frames, offset + chunk_frames) * 1000 / SED_SR),
            )
    merged: list[Interval] = []
    for interval in sorted(events, key=lambda item: (item.kind, item.start_ms)):
        if merged and merged[-1].kind == interval.kind and interval.start_ms <= merged[-1].end_ms:
            merged[-1].end_ms = max(merged[-1].end_ms, interval.end_ms)
        else:
            merged.append(interval)
    analysis = Analysis(
        job_id=spec.job_id,
        source=spec.source,
        source_sha256=source_sha256,
        duration_ms=duration_ms,
        turns=turns,
        single_speaker=single_speaker_intervals(turns, spec.options.boundary_guard_ms),
        events=[annotate_event(event, turns) for event in merged],
        versions={
            name: importlib.metadata.version(name) for name in ("torch", "pyannote.audio", "panns-inference")
        },
    )
    artifact = store.put_json(f"{reporter.root}/analysis.json", analysis.model_dump(mode="json"))
    csv_path = folder / "intervals.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as stream_csv:
        writer = csv.DictWriter(
            stream_csv,
            fieldnames=[
                "recording",
                "source_generation",
                "track",
                "start_ms",
                "end_ms",
                "speaker",
                "kind",
                "overlap",
                "score",
            ],
        )
        writer.writeheader()
        for track, spans in (
            ("speaker_turn", turns),
            ("single_speaker", analysis.single_speaker),
            ("event", analysis.events),
        ):
            for span in spans:
                writer.writerow(
                    {
                        "recording": spec.source.uri,
                        "source_generation": spec.source.generation,
                        "track": track,
                        **span.model_dump(),
                    }
                )
    return [artifact, store.put_file(f"{reporter.root}/intervals.csv", csv_path, "text/csv")]


_recognizer_model: Any = None


def _init_vosk(model_name: str) -> None:
    global _recognizer_model
    from vosk import Model, SetLogLevel

    SetLogLevel(-1)
    _recognizer_model = (
        Model(model_path=model_name) if Path(model_name).is_dir() else Model(model_name=model_name)
    )


def _transcribe_clip(path: str) -> dict[str, Any]:
    """Each task owns a recognizer; the loaded language model is reused per process."""
    from vosk import KaldiRecognizer

    recognizer = KaldiRecognizer(_recognizer_model, 16000)
    recognizer.SetWords(True)
    results = []
    with sf.SoundFile(path) as stream:
        while len(samples := stream.read(8000, dtype="int16")):
            if recognizer.AcceptWaveform(samples.tobytes()):
                results.append(json.loads(recognizer.Result()))
    results.append(json.loads(recognizer.FinalResult()))
    return {
        "text": " ".join(item.get("text", "") for item in results).strip(),
        "words": [word for item in results for word in item.get("result", [])],
        "status": "automatic_unreviewed",
    }


def transcribe(
    spec: JobSpec, store: RemoteStorage, folder: Path, reporter: Reporter, analysis_result_uri: str
) -> list[Artifact]:
    """Download/decode once, cut first, then run bounded Vosk processes with durable clip checkpoints."""
    from vosk import Model

    value = store.read_json(analysis_result_uri)
    if value is None:
        raise ValueError("Verified GPU result is missing")
    result = validate_result(store, value, spec, "gpu")
    manifest = next(a for a in result.artifacts if a.uri.endswith("/analysis.json"))
    analysis = Analysis.model_validate(read_artifact_json(store, manifest, folder))
    if analysis.source != spec.source or analysis.job_id != spec.job_id:
        raise ValueError("Analysis belongs to another source")
    spans = list(analysis.single_speaker)
    # Preserve isolated events as unreviewed candidates, not falsely attributed clean speech.
    spans += [
        event
        for event in analysis.events
        if not event.overlap
        and not any(span.start_ms < event.end_ms and span.end_ms > event.start_ms for span in spans)
    ]
    planned = plan_clips(spans, spec.options)
    reporter.report(
        "Downloading source",
        force=True,
        duration_ms=analysis.duration_ms,
        total_clips=len(planned),
        worker_limit=spec.options.cpu_workers,
        active_workers=0,
    )
    source, pcm = folder / "source.media", folder / "source.wav"
    store.download(spec.source, source)
    if digest_file(source) != analysis.source_sha256:
        raise ValueError("Source checksum differs from GPU analysis")
    reporter.report("Decoding audio", force=True)
    decode_audio(source, pcm, 16000)
    ready: list[tuple[Interval, str, Path]] = []
    records = []
    reporter.report("Checking saved clips", force=True)
    existing = store.record_uris(f"{spec.output_uri}/clips/")
    for index, span in enumerate(planned):
        identity = clip_id(analysis.source_sha256, span.start_ms, span.end_ms)
        record_uri = f"{spec.output_uri}/clips/{identity}/record.json"
        checkpoint = store.read_json(record_uri) if record_uri in existing else None
        if checkpoint:
            store.verify(Artifact.model_validate(checkpoint["audio"]))
            records.append(checkpoint)
            continue
        path = folder / f"{identity}.wav"
        with sf.SoundFile(pcm) as stream:
            stream.seek(span.start_ms * 16)
            sf.write(
                path, stream.read((span.end_ms - span.start_ms) * 16, dtype="int16"), 16000, subtype="PCM_16"
            )
        ready.append((span, identity, path))
        reporter.report("Cutting clips", index + 1, len(planned), "clips")
    reporter.report("Cutting clips", len(planned), len(planned), "clips", force=True)
    # Resolve/download the model once before spawning to avoid concurrent cache downloads.
    model_path = spec.options.vosk_model
    if ready and not Path(model_path).is_dir():
        reporter.report("Loading transcription model", force=True)
        warm_model = Model(model_name=model_path)
        del warm_model
    total_audio_ms = sum(span.end_ms - span.start_ms for span in planned)
    completed_ms = sum(record["end_ms"] - record["start_ms"] for record in records)
    reporter.report(
        "Transcribing clips",
        len(records),
        len(planned),
        "clips",
        force=True,
        completed_clips=len(records),
        total_clips=len(planned),
        processed_audio_ms=completed_ms,
        selected_audio_ms=total_audio_ms,
        duration_ms=analysis.duration_ms,
        active_workers=0,
    )
    if ready:
        with ProcessPoolExecutor(
            max_workers=spec.options.cpu_workers,
            mp_context=multiprocessing.get_context("spawn"),
            initializer=_init_vosk,
            initargs=(model_path,),
        ) as pool:
            # Bound outstanding futures to worker count; no full-audio arrays cross process boundaries.
            pending: dict[Any, tuple[Interval, str, Path]] = {}
            iterator = iter(ready)
            while True:
                while len(pending) < spec.options.cpu_workers:
                    item = next(iterator, None)
                    if item is None:
                        break
                    pending[pool.submit(_transcribe_clip, str(item[2]))] = item
                if not pending:
                    break
                reporter.report(
                    "Transcribing clips", len(records), len(planned), "clips", active_workers=len(pending)
                )
                future = next(as_completed(pending))
                span, identity, path = pending.pop(future)
                transcript = future.result()
                audio = store.put_file(
                    f"{spec.output_uri}/clips/{identity}/{identity}.wav", path, "audio/wav"
                )
                record = {
                    "clip_id": identity,
                    **span.model_dump(),
                    "audio": audio.model_dump(),
                    "source": spec.source.model_dump(),
                    "transcript": transcript,
                    "review_status": "draft",
                    "speaker_status": "unreviewed",
                    "events": [
                        e.model_dump()
                        for e in analysis.events
                        if e.start_ms < span.end_ms and e.end_ms > span.start_ms
                    ],
                }
                store.put_json(f"{spec.output_uri}/clips/{identity}/record.json", record)
                records.append(record)
                path.unlink()
                completed_ms += span.end_ms - span.start_ms
                reporter.report(
                    "Transcribing clips",
                    len(records),
                    len(planned),
                    "clips",
                    processed_audio_ms=completed_ms,
                    completed_clips=len(records),
                    total_clips=len(planned),
                    selected_audio_ms=total_audio_ms,
                    duration_ms=analysis.duration_ms,
                    active_workers=len(pending),
                )
    reporter.report("Saving clip manifest", force=True, active_workers=0)
    artifacts = [Artifact.model_validate(record["audio"]) for record in records]
    for record in records:
        artifacts.append(store.put_json(f"{spec.output_uri}/clips/{record['clip_id']}/record.json", record))
    return [
        *artifacts,
        store.put_json(
            f"{reporter.root}/clips.json",
            {
                "job_id": spec.job_id,
                "clips": records,
                "duration_ms": analysis.duration_ms,
                "selected_audio_ms": total_audio_ms,
            },
        ),
    ]


def run_stage(
    spec_uri: str, stage: Literal["gpu", "cpu"], attempt: int, analysis_result_uri: str = ""
) -> None:
    """Write completion last; failure never masquerades as a successful handoff."""
    store = RemoteStorage()
    spec = JobSpec.model_validate(store.read_json(spec_uri))
    root = f"{spec.output_uri}/{stage}/attempt-{attempt}"
    reporter = Reporter(store, root)
    done = store.read_json(f"{root}/done.json")
    if done:
        validate_result(store, done, spec, stage)
        return
    reporter.start()
    try:
        with TemporaryDirectory(prefix="emotion-stage-") as directory:
            folder = Path(directory)
            artifacts = (
                analyze(spec, store, folder, reporter)
                if stage == "gpu"
                else transcribe(spec, store, folder, reporter, analysis_result_uri)
            )
        result = StageResult(
            job_id=spec.job_id,
            stage=stage,
            artifacts=artifacts,
            elapsed_seconds=time.monotonic() - reporter.started,
        )
        store.put_json(f"{root}/done.json", result.model_dump(mode="json"))
        reporter.report("Complete", 1, 1, "stage", force=True)
        reporter.close("completed")
    except Exception as exc:
        reporter.close("failed")
        logger.exception("Remote stage failed")
        store.put_json(
            f"{root}/error.json",
            {
                "error_type": type(exc).__name__,
                "locations": [
                    {"file": Path(frame.filename).name, "function": frame.name, "line": frame.lineno}
                    for frame in traceback.extract_tb(exc.__traceback__)[-8:]
                ],
                "message": "Stage failed; inspect private pod logs. Completed artifacts are retained.",
            },
        )
        raise
