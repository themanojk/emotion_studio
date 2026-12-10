# Remote GPU and CPU processing

Remote processing prepares a durable job from an authenticated `gs://voice-emotion/...` recording.
Use only authorized media. Preparing a job is free of RunPod compute; **Start paid processing** is
an explicit separate action. Every generated artifact is under `GPU_POC/<tenant>/<project>/<job>/`.
The original object stays in place and its GCS generation is pinned.

## Setup

Run the API and `make remote-worker` on a durable host, outside either disposable pod. Apply the
Alembic migrations first. Use Postgres for concurrent coordinators. Copy the remote-processing
settings from `.env.example` into a local ignored `.env`. Keep the coordinator alive through cleanup.

The coordinator uses Google application default credentials (`GOOGLE_APPLICATION_CREDENTIALS`
may point to an ignored, restricted service-account JSON) and a RunPod API key. It needs source
read, output read/write, and URL signing permissions. User ADC can sign through
`EMOTION_CLIPS_GCS_SIGNER_EMAIL` with IAM signBlob permission. Never commit keys or signed URLs.

The direct-install path uses a public Python image, so no private container registry is required.
Store the authorized GCS JSON and Hugging Face token as encrypted RunPod Secrets, then configure
only their names. Pod environment values reference those Secrets. The HF account must have accepted
the speaker model terms. Pods receive neither the RunPod API key nor the database URL.

Publish source with `core.remote_bootstrap.bundle_worker(Path(repo_root), RemoteStorage())` from a
Python process that has loaded the local environment. Verify the returned Artifact with
`RemoteStorage.verify`, then set `EMOTION_CLIPS_RUNPOD_BUNDLE_URI` and
`EMOTION_CLIPS_RUNPOD_BUNDLE_SHA256` and restart the API/coordinator. The bundle allowlists Python
source, locked dependencies and configuration; it excludes media, `.env`, keys and symlinks.
An alternative prebuilt-image Dockerfile is in `deploy/remote-worker.Dockerfile`.

## Processing and recovery

1. GPU allocation selects only configured approved candidates within the live catalog price cap.
   A confirmed capacity rejection advances to the next candidate. Ambiguous creation responses
   are reconciled by deterministic pod name; they never blindly launch another pod.
2. The pod installs dependencies, verifies the worker archive, downloads/decodes the recording,
   identifies ordinary speaker turns and overlap, and detects configured sound events across the
   complete track. Isolated laughter is retained; uncertain speaker ownership stays null.
3. The GPU writes analysis JSON, interval CSV and a completion manifest. The coordinator verifies
   all artifact references before terminating its owned GPU pod. CPU allocation waits until the
   GPU is confirmed gone.
4. The CPU downloads/decodes the source once, plans and cuts non-overlapping clips, and transcribes
   through a bounded Vosk process pool. Models stay loaded per process. Clip IDs are deterministic
   from source SHA-256 and start/end milliseconds. Existing validated clip checkpoints are reused.
5. Clips, transcripts and manifests remain in GCS with draft/unreviewed status. This workflow does
   not automatically import them into the reviewed library or publish a dataset.

Failed jobs can be restarted explicitly. A verified GPU result survives a CPU retry. An unresolved
pod-create response blocks restart until reconciled. Cancellation and timeout terminate only pods
whose exact job name matches; unrelated account pods are never deleted.

## Dashboard and cost limits

The Remote processing page polls every five seconds, including in background tabs. It displays
GPU/CPU allocation, provider state, automatic-stop time, per-step durations, setup checkpoints,
model loading, speech/overlap analysis, events, clipping and transcription. CPU details distinguish
allocated cores from workers with assigned clips; they are not hardware utilization measurements.
Clip counts show completed versus planned work.

Bootstrap checkpoints use a short-lived signed PUT restricted to one job's `bootstrap.json` object.
Workers send timed progress and heartbeats. The dashboard preserves step histories across retries.
The completed audio time for segmentation is approximate coverage of uniformly spaced overlapping
windows in that pass, not finished diarization. Other model passes retain their own percentages.
No overall percentage or finish time is invented. Estimates use observed throughput for the current
step only. Installation/model-loading steps can have elapsed time without a meaningful percentage.

Provider `stopAt` bounds each allocation, including installation. The coordinator also enforces the
stage deadline and deletes the pod afterward. If the coordinator stops, compute still stops at the
provider deadline, but retained storage may incur charges until cleanup resumes. Catalog rates and
allocation timers are estimates, not a provider invoice; disk, transfer and taxes are additional.

## Validation and known limits

Tests cover lifecycle ordering, cancellation, capacity fallback, lost create responses, artifact
integrity, real FFmpeg cuts, CPU resume, NumPy progress counters, timed checkpoints and dashboard
states. Local model tests use doubles: quality and total runtime require a representative GPU run.
The first live GPU attempt exposed a NumPy counter serialization bug; its regression is now covered.
Failed-step diagnostics retain exception type and code locations without copying credential-bearing
exception text. Detailed step history is available only for runs using the updated worker bundle.
