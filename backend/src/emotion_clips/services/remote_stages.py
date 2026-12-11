"""Disposable GPU/CPU stages. Only GCS credentials are needed; no database or RunPod key."""

from __future__ import annotations

import csv
import importlib.metadata
import json
import logging
import multiprocessing
import os
import threading
import time
import traceback
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Literal

import numpy as np
import soundfile as sf

from ..core.media import digest_file
from ..core.remote_contract import Analysis, Artifact, Interval, JobSpec, StageResult, clip_id
from ..core.remote_metrics import ResourceSampler
from ..core.remote_model_cache import cached_model
from ..core.remote_progress import Timeline
from ..core.remote_storage import RemoteStorage
from ..core.settings import get_settings
from ..pipeline.remote import annotate_event, decode_audio, plan_clips, single_speaker_intervals

logger = logging.getLogger(__name__)


class Reporter:
    """Publish real units, not an invented overall percentage."""

    def __init__(self, store: RemoteStorage, root: str, parent: Reporter | None = None) -> None:
        self.store, self.root = store, root
        self.parent = parent
        self.started = time.monotonic()
        self.last_write = 0.0
        self.details: dict[str, Any] = {}
        self.timeline = Timeline()
        self.stopped = threading.Event()
        self.heartbeat: threading.Thread | None = None
        self.sampler = ResourceSampler()

    def start(self) -> None:
        """Keep model loading visible even when the model provides no progress callbacks."""

        def beat() -> None:
            ticks = 0
            while not self.stopped.wait(2):
                with self.timeline.lock:
                    step = self.timeline.steps[-1]["name"] if self.timeline.steps else "Starting worker"
                    self.timeline.details.update(self.sampler.sample(step))
                ticks += 1
                if ticks % 5 == 0:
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
            if self.parent:
                snapshot = self.timeline.snapshot()
                self.parent.report(
                    snapshot["step"],
                    snapshot.get("completed"),
                    snapshot.get("total"),
                    snapshot.get("unit", ""),
                    **{
                        key: value
                        for key, value in snapshot.items()
                        if key
                        not in {
                            "step",
                            "completed",
                            "total",
                            "unit",
                            "steps",
                            "updated_at",
                            "elapsed_seconds",
                            "step_elapsed_seconds",
                        }
                    },
                )

    def close(self, status: str) -> None:
        """Stop heartbeats and persist the final step status."""
        self.stopped.set()
        if self.heartbeat:
            self.heartbeat.join(timeout=65)
        with self.timeline.lock:
            step = self.timeline.steps[-1]["name"] if self.timeline.steps else "Starting worker"
            self.timeline.details.update(self.sampler.sample(step))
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
    if isinstance(store, RemoteStorage):
        context = threading.local()

        def verify(artifact: Artifact) -> None:
            if not hasattr(context, "store"):
                context.store = RemoteStorage()
            context.store.verify(artifact)

        with ThreadPoolExecutor(max_workers=8) as checks:
            list(checks.map(verify, result.artifacts))
    else:
        for artifact in result.artifacts:
            store.verify(artifact)
    if spec.recordings:
        indexes = [a for a in result.artifacts if a.uri.endswith("/batch-index.json")]
        if len(indexes) != 1:
            raise ValueError("Batch completion requires one verified recording index")
        with TemporaryDirectory() as directory:
            index = read_artifact_json(store, indexes[0], Path(directory))
        expected = {child.job_id: child for child in spec.recordings}
        entries = index.get("recordings", [])
        if len(entries) != len(expected) or {entry["job_id"] for entry in entries} != set(expected):
            raise ValueError("Batch index does not match selected recordings")
        for entry in entries:
            child = JobSpec.model_validate(expected[entry["job_id"]].model_dump())
            if not entry["result_uri"].startswith(child.output_uri + f"/{stage}/"):
                raise ValueError("Recording result escaped its stage folder")
            child_result = store.read_json(entry["result_uri"])
            if child_result is None:
                raise ValueError("Recording completion is missing")
            validate_result(store, child_result, child, stage)
    return result


def analyze(spec: JobSpec, store: RemoteStorage, folder: Path, reporter: Reporter) -> list[Artifact]:
    """Analyze the complete recording with ordinary overlap-aware speaker tracks and events."""
    import torch

    from ..core.categories import event_categories
    from ..pipeline.detect import SED_FPS, SED_SR, SoundDetector, detect_laughs
    from ..pipeline.speakers import PyannoteDiarizer

    device = spec.options.device
    if device == "cuda" and not torch.cuda.is_available():
        raise RuntimeError("GPU stage requires CUDA; refusing silent CPU fallback")
    if device == "cpu":  # a CPU machine's analysis: all its cores (the pod pins the BLAS pools to 1)
        torch.set_num_threads(int(os.environ.get("EMOTION_ANALYSIS_THREADS") or os.cpu_count() or 1))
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
    diarizer = PyannoteDiarizer(spec.options.diarization_model, settings.hf_token, device)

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
    if device == "cuda":
        torch.cuda.empty_cache()
    reporter.report("Loading event model", force=True, duration_ms=duration_ms)
    categories = event_categories()
    detector = SoundDetector(device, categories)
    event_pcm = folder / "events.wav"
    decode_audio(source, event_pcm, SED_SR)
    events: list[Interval] = []
    # the frame scores of the whole recording too, so the app can find moments without listening again
    frames: dict[str, list[np.ndarray]] = {}
    with sf.SoundFile(event_pcm) as stream:
        total_frames = len(stream)
        chunk_frames = 60 * SED_SR
        # One second of context across chunk boundaries; merge duplicated detections below.
        for offset in range(0, total_frames, chunk_frames):
            start = max(0, offset - SED_SR)
            stream.seek(start)
            chunk = stream.read(chunk_frames + offset - start, dtype="float32")
            scores = detector.frame_probs(chunk, SED_SR)
            skip = round((offset - start) / SED_SR * SED_FPS)  # the second of context before it
            take = round(min(chunk_frames, total_frames - offset) / SED_SR * SED_FPS)
            for name, values in scores.items():
                frames.setdefault(name, []).append(np.asarray(values[skip : skip + take], dtype=np.float32))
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
    scores_path = folder / "scores.npz"
    stitched: dict[str, Any] = {name: np.concatenate(parts) for name, parts in frames.items()}
    np.savez_compressed(scores_path, **stitched)
    return [
        artifact,
        store.put_file(f"{reporter.root}/intervals.csv", csv_path, "text/csv"),
        store.put_file(f"{reporter.root}/scores.npz", scores_path, "application/octet-stream"),
    ]


_recognizer_model: Any = None


def _init_vosk(model_name: str) -> None:
    global _recognizer_model
    from vosk import Model, SetLogLevel

    SetLogLevel(-1)
    _recognizer_model = (
        Model(model_path=model_name) if Path(model_name).is_dir() else Model(model_name=model_name)
    )


def _vosk_ready() -> bool:
    """A completed pool task proves at least one initializer has loaded the model."""
    return True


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


def _cut_clip(pcm: Path, span: Interval, target: Path) -> None:
    """Independent file handles let bounded cutters share decoded PCM without sharing seeks."""
    with sf.SoundFile(pcm) as stream:
        stream.seek(span.start_ms * 16)
        audio = stream.read((span.end_ms - span.start_ms) * 16, dtype="int16")
    if len(audio) != (span.end_ms - span.start_ms) * 16:
        raise ValueError("Clip interval exceeds decoded audio")
    sf.write(target, audio, 16000, subtype="PCM_16")


def _persist_clip(
    store: RemoteStorage,
    spec: JobSpec,
    analysis: Analysis,
    item: tuple[Interval, str, Path],
    transcript: dict[str, Any],
) -> tuple[dict[str, Any], Artifact]:
    """Publish audio before its checkpoint; only fully saved clips count as completed."""
    span, identity, path = item
    audio = store.put_file(f"{spec.output_uri}/clips/{identity}/{identity}.wav", path, "audio/wav")
    record = {
        "clip_id": identity,
        **span.model_dump(),
        "audio": audio.model_dump(),
        "source": spec.source.model_dump(),
        "transcript": transcript,
        "review_status": "draft",
        "speaker_status": "unreviewed",
        "events": [
            event.model_dump()
            for event in analysis.events
            if event.start_ms < span.end_ms and event.end_ms > span.start_ms
        ],
    }
    checkpoint = store.put_json(f"{spec.output_uri}/clips/{identity}/record.json", record)
    path.unlink()
    return record, checkpoint


def transcribe(
    spec: JobSpec, store: RemoteStorage, folder: Path, reporter: Reporter, analysis_result_uri: str
) -> list[Artifact]:
    """Download/decode once, cut first, then run bounded Vosk processes with durable clip checkpoints."""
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
    for span in planned:
        identity = clip_id(analysis.source_sha256, span.start_ms, span.end_ms)
        record_uri = f"{spec.output_uri}/clips/{identity}/record.json"
        checkpoint = store.read_json(record_uri) if record_uri in existing else None
        if checkpoint:
            store.verify(Artifact.model_validate(checkpoint["audio"]))
            records.append(checkpoint)
            continue
        path = folder / f"{identity}.wav"
        ready.append((span, identity, path))
    cut_workers = min(get_settings().remote_cut_workers, max(1, len(ready)))
    reporter.report(
        "Cutting clips",
        len(records),
        len(planned),
        "clips",
        force=True,
        worker_limit=cut_workers,
        active_workers=0,
    )
    with ThreadPoolExecutor(max_workers=cut_workers) as cutters:
        pending_cuts: dict[Any, tuple[Interval, str, Path]] = {}
        remaining = iter(ready)
        cut_count = len(records)
        while True:
            while len(pending_cuts) < cut_workers:
                item = next(remaining, None)
                if item is None:
                    break
                pending_cuts[cutters.submit(_cut_clip, pcm, item[0], item[2])] = item
            if not pending_cuts:
                break
            future = next(as_completed(pending_cuts))
            future.result()
            pending_cuts.pop(future)
            cut_count += 1
            reporter.report(
                "Cutting clips", cut_count, len(planned), "clips", active_workers=len(pending_cuts)
            )
    reporter.report("Cutting clips", len(planned), len(planned), "clips", force=True, active_workers=0)
    model_path = spec.options.vosk_model
    if ready:
        model_path = str(cached_model(model_path, reporter.report))
        reporter.report(
            "Loading transcription workers",
            force=True,
            worker_limit=spec.options.cpu_workers,
            active_workers=0,
        )
    total_audio_ms = sum(span.end_ms - span.start_ms for span in planned)
    completed_ms = sum(record["end_ms"] - record["start_ms"] for record in records)
    reporter.report(
        "Loading transcription workers" if ready else "Transcribing clips",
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
    record_artifacts: dict[str, Artifact] = {}
    if ready:
        upload_workers = get_settings().remote_upload_workers
        upload_context = threading.local()

        def persist(
            item: tuple[Interval, str, Path], transcript: dict[str, Any]
        ) -> tuple[dict[str, Any], Artifact]:
            # Each upload thread owns its HTTP session; test stores remain shared in memory.
            if not hasattr(upload_context, "store"):
                upload_context.store = RemoteStorage() if isinstance(store, RemoteStorage) else store
            return _persist_clip(upload_context.store, spec, analysis, item, transcript)

        with (
            ProcessPoolExecutor(
                max_workers=spec.options.cpu_workers,
                mp_context=multiprocessing.get_context("spawn"),
                initializer=_init_vosk,
                initargs=(model_path,),
            ) as pool,
            ThreadPoolExecutor(max_workers=upload_workers) as uploads,
        ):
            pool.submit(_vosk_ready).result()
            pending: dict[Any, tuple[Interval, str, Path]] = {}
            saving: dict[Any, tuple[Interval, str, Path]] = {}
            iterator = iter(ready)
            while True:
                while (
                    len(pending) < spec.options.cpu_workers
                    and len(pending) + len(saving) < spec.options.cpu_workers + upload_workers
                ):
                    item = next(iterator, None)
                    if item is None:
                        break
                    pending[pool.submit(_transcribe_clip, str(item[2]))] = item
                if not pending and not saving:
                    break
                reporter.report(
                    "Transcribing and uploading clips",
                    len(records),
                    len(planned),
                    "clips",
                    active_workers=len(pending),
                    active_uploads=len(saving),
                    upload_worker_limit=upload_workers,
                    completed_clips=len(records),
                    total_clips=len(planned),
                    processed_audio_ms=completed_ms,
                )
                # When uploads are full, wait for their completion instead of growing a queue.
                available = list(saving) + (list(pending) if len(saving) < upload_workers else [])
                future = next(as_completed(available))
                if future in pending:
                    item = pending.pop(future)
                    saving[uploads.submit(persist, item, future.result())] = item
                else:
                    saving.pop(future)
                    record, checkpoint = future.result()
                    record_artifacts[record["clip_id"]] = checkpoint
                    records.append(record)
                    completed_ms += record["end_ms"] - record["start_ms"]
            reporter.report(
                "Transcribing and uploading clips",
                len(records),
                len(planned),
                "clips",
                force=True,
                completed_clips=len(records),
                total_clips=len(planned),
                processed_audio_ms=completed_ms,
                active_workers=0,
                active_uploads=0,
            )
    reporter.report("Saving clip manifest", force=True, active_workers=0, active_uploads=0)
    records.sort(key=lambda record: (record["start_ms"], record["end_ms"], record["clip_id"]))
    artifacts = [Artifact.model_validate(record["audio"]) for record in records]
    for record in records:
        record_artifact = record_artifacts.get(record["clip_id"])
        artifacts.append(
            record_artifact
            if record_artifact is not None
            else store.put_json(f"{spec.output_uri}/clips/{record['clip_id']}/record.json", record)
        )
    from .remote_annotations import annotation_record

    reporter.report("Exporting annotation records", 0, len(records), "annotations", force=True)
    annotations = [
        annotation_record(spec, analysis, record, number) for number, record in enumerate(records, 1)
    ]
    context = threading.local()

    def save_annotation(annotation: dict[str, Any]) -> Artifact:
        if not hasattr(context, "store"):
            context.store = RemoteStorage() if isinstance(store, RemoteStorage) else store
        saved: Artifact = context.store.put_json(
            f"{spec.output_uri}/annotations/{annotation['clip_id']}.json", annotation
        )
        return saved

    with ThreadPoolExecutor(max_workers=get_settings().remote_upload_workers) as uploads:
        for artifact in uploads.map(save_annotation, annotations):
            artifacts.append(artifact)
    export_manifest = folder / "manifest.jsonl"
    export_manifest.write_text(
        "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in annotations), encoding="utf-8"
    )
    artifacts.append(
        store.put_file(spec.output_uri + "/manifest.jsonl", export_manifest, "application/x-ndjson")
    )
    reporter.report("Exporting annotation records", len(records), len(records), "annotations", force=True)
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


SPLIT_SETTINGS = "library-split.json"  # what a Library split sends its CPU machine (no secrets)
SPLIT_THREADS = 6  # recognisers at once on a rented CPU machine (a split here uses up to 8)


def split_clips(
    spec: JobSpec, store: RemoteStorage, folder: Path, reporter: Reporter, analysis_result_uri: str
) -> list[Artifact]:
    """A Library "Split by speaker" on a rented CPU machine: the same clip list a split on the
    Mac makes (services/split.py), from the GPU's speaker turns and sound scores. Only the list
    (words, times, tags) comes back; the Library cuts the audio and saves the clips itself."""
    import re

    from ..pipeline.asr import VoskASR
    from ..pipeline.split import plan_split

    settings = store.read_json(f"{spec.output_uri}/{SPLIT_SETTINGS}")
    if settings is None:
        raise ValueError("The split's settings are missing")
    value = store.read_json(analysis_result_uri)
    if value is None:
        raise ValueError("Verified GPU result is missing")
    result = validate_result(store, value, spec, "gpu")
    manifest = next(a for a in result.artifacts if a.uri.endswith("/analysis.json"))
    analysis = Analysis.model_validate(read_artifact_json(store, manifest, folder))
    if analysis.source != spec.source or analysis.job_id != spec.job_id:
        raise ValueError("Analysis belongs to another source")
    scores = next((a for a in result.artifacts if a.uri.endswith("/scores.npz")), None)
    if scores is None:
        raise ValueError("The GPU sent no sound scores (its worker bundle is older than this split)")
    reporter.report("Downloading source", force=True, duration_ms=analysis.duration_ms)
    source = folder / "source.media"
    store.download(spec.source, source)
    if digest_file(source) != analysis.source_sha256:
        raise ValueError("Source checksum differs from GPU analysis")
    reporter.report("Decoding audio", force=True)
    # 16 kHz mono, the rate the recogniser listens at (this machine has no resampler)
    pcm = folder / "source.wav"
    decode_audio(source, pcm, 16000)
    y, sr = sf.read(pcm, dtype="float32")
    store.download(scores, folder / "scores.npz")
    with np.load(folder / "scores.npz") as saved:
        probs = {name: saved[name] for name in saved.files}
    raw = [(t.start_ms / 1000, t.end_ms / 1000, t.speaker or "unknown") for t in analysis.turns]
    reporter.report("Loading speech recogniser", force=True)
    asr = VoskASR(str(cached_model(str(settings["vosk_model"]), reporter.report)))
    count = re.compile(r"(\d+) of (\d+)")

    def report(text: str, _pct: int | None = None) -> None:
        got = count.search(text)
        if got:
            reporter.report("Transcribing and cutting", int(got[1]), int(got[2]), "stretches")

    plan = plan_split(
        raw,
        y,
        sr,
        probs,
        source_id=int(settings["source_id"]),
        run_id=int(settings["run_id"]),
        names=[str(n) for n in settings["names"]],
        detect={k: float(v) for k, v in settings["detect"].items()},
        asr=asr,
        # each recogniser of the big Hindi model holds GBs: 15 at once killed a 32 GB machine
        threads=int(settings.get("threads") or min(SPLIT_THREADS, max(1, (os.cpu_count() or 2) - 1))),
        report=report,
    )
    reporter.report("Saving clip list", force=True, clips=len(plan.rows))
    rows_path = folder / "metadata.jsonl"
    rows_path.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in plan.rows), encoding="utf-8"
    )
    return [
        store.put_file(f"{reporter.root}/metadata.jsonl", rows_path, "application/x-ndjson"),
        store.put_json(
            f"{reporter.root}/split.json",
            {"job_id": spec.job_id, "turns": plan.turns, "stats": plan.stats, "voices": plan.voices},
        ),
    ]


def run_stage(
    spec_uri: str,
    stage: Literal["gpu", "cpu"],
    attempt: int,
    analysis_result_uri: str = "",
    *,
    root_suffix: str = "",
    parent_reporter: Reporter | None = None,
    split: bool = False,
) -> None:
    """Write completion last; failure never masquerades as a successful handoff."""
    store = RemoteStorage()
    spec = JobSpec.model_validate(store.read_json(spec_uri))
    if spec.recordings:
        run_batch_stage(spec, stage, attempt, analysis_result_uri, store)
        return
    root = f"{spec.output_uri}/{stage}/{root_suffix or f'attempt-{attempt}'}"
    reporter = Reporter(store, root, parent_reporter)
    done = store.read_json(f"{root}/done.json")
    if done:
        validate_result(store, done, spec, stage)
        return
    reporter.start()
    try:
        with TemporaryDirectory(prefix="emotion-stage-") as directory:
            folder = Path(directory)
            if stage == "gpu":
                artifacts = analyze(spec, store, folder, reporter)
            elif split:
                artifacts = split_clips(spec, store, folder, reporter, analysis_result_uri)
            else:
                artifacts = transcribe(spec, store, folder, reporter, analysis_result_uri)
        reporter.report("Saving resource measurements", force=True)
        reporter.close("completed")
        artifacts.append(
            store.put_json(
                f"{root}/resources.json",
                {
                    "samples": reporter.sampler.samples,
                    "summary": {
                        k: v
                        for k, v in reporter.timeline.details.items()
                        if k.startswith(("cpu_", "memory_", "metrics_"))
                    },
                },
            )
        )
        result = StageResult(
            job_id=spec.job_id,
            stage=stage,
            artifacts=artifacts,
            elapsed_seconds=time.monotonic() - reporter.started,
        )
        store.put_json(f"{root}/done.json", result.model_dump(mode="json"))
        reporter.report("Complete", 1, 1, "stage", force=True)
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


def run_batch_stage(
    spec: JobSpec,
    stage: Literal["gpu", "cpu"],
    attempt: int,
    analysis_result_uri: str,
    store: RemoteStorage,
) -> None:
    """Reuse one installed pod for all recordings; publish batch completion only after every result."""
    root = f"{spec.output_uri}/{stage}/attempt-{attempt}"
    reporter = Reporter(store, root)
    reporter.start()
    try:
        gpu_results: dict[str, str] = {}
        if stage == "cpu":
            gpu_done = store.read_json(analysis_result_uri)
            if gpu_done is None:
                raise ValueError("GPU batch handoff is missing")
            result = validate_result(store, gpu_done, spec, "gpu")
            artifact = next(a for a in result.artifacts if a.uri.endswith("/batch-index.json"))
            with TemporaryDirectory() as folder:
                index = read_artifact_json(store, artifact, Path(folder))
            gpu_results = {entry["job_id"]: entry["result_uri"] for entry in index["recordings"]}
        entries = []
        for number, recording in enumerate(spec.recordings):
            child = JobSpec.model_validate(recording.model_dump())
            reporter.report(
                f"{stage.upper()}: recording {number + 1} of {len(spec.recordings)}",
                number,
                len(spec.recordings),
                "recordings",
                force=True,
                current_recording=child.source.uri.rsplit("/", 1)[-1],
                current_job_id=child.job_id,
                batch_completed=number,
                batch_total=len(spec.recordings),
            )
            suffix = f"batch-{spec.job_id}-{attempt}"
            result_uri = f"{child.output_uri}/{stage}/{suffix}/done.json"
            for previous_attempt in range(attempt - 1, 0, -1):
                previous_uri = f"{child.output_uri}/{stage}/batch-{spec.job_id}-{previous_attempt}/done.json"
                previous_done = store.read_json(previous_uri)
                if previous_done:
                    validate_result(store, previous_done, child, stage)
                    result_uri = previous_uri
                    break
            if result_uri != f"{child.output_uri}/{stage}/{suffix}/done.json":
                pass  # Reuse this recording's verified completion from an earlier batch attempt.
            elif stage == "gpu" and child.analysis_result_uri:
                result_uri = child.analysis_result_uri
            else:
                run_stage(
                    child.output_uri + "/spec.json",
                    stage,
                    attempt,
                    gpu_results.get(child.job_id, ""),
                    root_suffix=suffix,
                    parent_reporter=reporter,
                )
            done = store.read_json(result_uri)
            if done is None:
                raise ValueError("Recording finished without a persisted result")
            validate_result(store, done, child, stage)
            entries.append({"job_id": child.job_id, "source_uri": child.source.uri, "result_uri": result_uri})
            reporter.report(
                f"{stage.upper()}: recording {number + 1} of {len(spec.recordings)}",
                number + 1,
                len(spec.recordings),
                "recordings",
                force=True,
                batch_completed=number + 1,
            )
        artifact = store.put_json(root + "/batch-index.json", {"recordings": entries})
        reporter.close("completed")
        store.put_json(
            root + "/done.json",
            StageResult(
                job_id=spec.job_id,
                stage=stage,
                artifacts=[artifact],
                elapsed_seconds=time.monotonic() - reporter.started,
            ).model_dump(mode="json"),
        )
    except Exception as exc:
        reporter.close("failed")
        store.put_json(root + "/error.json", {"error_type": type(exc).__name__})
        raise
