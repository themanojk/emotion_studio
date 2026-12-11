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

1. GPU allocation selects only configured approved candidates (`RUNPOD_GPU_CANDIDATES`, else
   just `RUNPOD_GPU_TYPE`) within the live catalog price cap; a CPU pod is launched only within
   `RUNPOD_MAX_CPU_HOURLY_USD`. A confirmed capacity rejection advances to the next candidate; a
   new Start tries every candidate again. Ambiguous creation responses are reconciled by
   deterministic pod name; they never blindly launch another pod. A creation RunPod still doesn't
   list 15 min after the stage's time limit is treated as never created, so it can't hold up the
   team's other jobs. A pod that can't be prepared (e.g. a link can't be signed) fails before
   anything is launched.

Who may do what: any writer may create drafts and cancel; starting, batching and reprocessing
spend money and are for owners and admins. Sources must be in the shared recording folder
(`REMOTE_RECORDING_PREFIX`), never another team's uploads or anyone's outputs. The coordinator
(`make remote-worker`) looks after every team's jobs.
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

### Persistent CPU model cache and parallel cutting

Set `EMOTION_CLIPS_RUNPOD_CPU_GLOBAL_VOLUME` to an existing RunPod Global Volume ID.
Only CPU pods mount it, at `/model-cache`; models occupy the isolated
`emotion-studio/models` subdirectory. Compute cleanup never deletes the volume.
Global-volume usage pricing is separate from regional network-volume pricing.
The first CPU run downloads the model, retaining partial bytes for HTTP Range resume,
checks ZIP CRCs and required files, extracts it, and writes a SHA-256 receipt.
Subsequent runs use the extracted directory. The receipt records the downloaded archive's
checksum; it is not an independently published upstream authenticity signature.
Keep a single cache-populating CPU job active until the initial cache is ready.
Download, verification, extraction, and worker loading appear as separate timed steps.
A model still needs loading into each Vosk process on every new CPU pod.

Clip creation uses `EMOTION_CLIPS_REMOTE_CUT_WORKERS` bounded threads (default four),
each with an independent reader over the single decoded local PCM file. Completed
clip records are listed once and skipped on retry. No recording is divided into large
chunks, so clip intervals crossing arbitrary partitions remain intact. GCS artifacts
continue to live under `GPU_POC`; the mounted volume is only a model cache.

Set `EMOTION_CLIPS_REMOTE_VOSK_CACHE_MANIFEST` to the cached model's GCS manifest.
The worker verifies its pinned archive generation and SHA-256, extracts on container disk,
then copies the extracted files into a checksum-specific directory on the global volume.
It writes a readiness receipt last. This path does not rely on atomic rename, file locking,
or permission bits, which global volumes do not support. A retry reuses a complete cache;
if population was interrupted, it repopulates from GCS. Do not populate the same model
from concurrent jobs. Local scratch files are discarded after population.

The worker samples cgroup-v2 CPU and memory counters approximately every two seconds,
including child processes. Dashboard RAM includes file cache; `resources.json` also
records working-set estimates, CPU core equivalents, averages, peaks, throttling, and
step-labelled samples. Unavailable counters are explicitly marked unavailable. Resource
samples start when the Python worker starts; installation time is shown in the bootstrap
step history, not included in the resource samples. Compare identical inputs and cache
states when evaluating CPU sizes; first population time is separate from warm-cache runs.

`EMOTION_CLIPS_REMOTE_UPLOAD_WORKERS` defaults to eight. Transcription and uploads use
separate bounded pools; at most eight upload tasks and the configured transcription tasks
are outstanding. Each upload thread has its own GCS client. Audio is persisted before its
record checkpoint, and a clip counts as completed only after both uploads succeed. A failed
upload retains the local WAV while the pod exists; a later retry reuses durable checkpoints.
Final manifests are sorted deterministically and newly saved metadata is not uploaded twice.

## Shared batches and annotation exports

Select recordings in the dashboard and choose **Prepare selected** to create one draft batch.
**Start shared paid batch** is the explicit paid action. Completed recordings are marked Processed
and excluded until **Prepare reprocess** creates a new draft. Each recording links to its results.
The GPU processes all recordings first, then is released; the CPU processes them all next and is
released. Setup occurs once per stage. The configured timeout is shared by the whole stage, so
choose a batch small enough to fit it. Resume the parent batch after a failure; do not start its
members individually. Saved clip checkpoints and completed recording stages are reused.

The recording list uses `REMOTE_RECORDING_PREFIX` (default `audio/`, maximum 500 listed objects).
This is a shared administrator-configured input folder; job state/results remain project scoped.

Each recording writes `annotations/<clip-id>.json` and `manifest.jsonl` using the existing
`aayam-expressive-1.0` schema. Audio references are relative to that recording's output root, and point
to the existing 16 kHz WAVs so this export creates no second audio copy. Native archive is null;
24 kHz training audio is not claimed. The internal `clips/<id>/record.json` remains a resume checkpoint.
Only explicit reprocessing produces a separate result set; normal retries keep deterministic paths.

## From the Library

Tick recordings in the Library, choose **Remote GPU** and **Analyse audio**: each recording gets an
app job (a `runs` row, kind `analyse`, `params.where = "gpu"`) backed by a GPU-only remote job
(`state.only = "gpu"`, no CPU stage). The coordinator, which `make dev` now starts, copies the
pod's steps onto that job after every pass (`services/remote_library.sync_all`), so the Library's
Processing panel and Job history show them: waiting for a GPU, starting the machine, installing,
downloading, loading models, finding who speaks, scoring sounds, checking, removing the machine,
bringing the analysis in. Cancel and Try again in the Library act on the remote job.

When the GPU result is verified, the speaker turns (and, from bundles that send `scores.npz`, the
frame scores) are saved where a local analysis saves them, so Find laughs, Build and Split reuse
them. Older bundles send no frame scores: Find laughs then scores the sounds on this Mac once.
Publish a new bundle (above) to get them.

**Split by speaker** with Remote GPU runs the same analysis on a GPU, then a CPU machine
(`state.mode = "split"`, the stage runs with `--split`). The CPU machine makes the clip list with
the split's own code (`pipeline/split.plan_split`, shared with a split on this Mac): solo
stretches, transcribed with Vosk, cut at pauses, laughs and smiles tagged. It reads the settings
the Library wrote next to the spec (`library-split.json`: run, voice names, detector settings,
Vosk model; nothing secret) and uploads `metadata.jsonl` and `split.json`. The Library then cuts
the audio and saves the clips with the import a local split uses (drafts, or approved by "auto"
when the project approves automatically). The Library job lists both machines' steps. A split
needs the GPU's frame scores, so it needs a bundle that sends `scores.npz` and has the `--split`
stage: publish one first. Find laughs always runs on this Mac.

**Remote CPU** (the Library's third choice, `where: "cpu"`): an analysis or a split with no GPU.
The job's spec asks for `options.device = "cpu"`, and both its stages go to one shared CPU machine
that also installs the analysis's packages (`EMOTION_EXTRAS=remote-cpu,remote-gpu`, plus the HF
token) and runs one recording at a time on all its cores (`EMOTION_ANALYSIS_THREADS`). Finding who
speaks when takes roughly 3 to 5 times as long as on the GPU, at about the same hourly price; it
needs the shared machines on. Its steps say "CPU machine" (plans `analyse@cpu`, `split@cpu`).

**Shared machines** (`EMOTION_CLIPS_REMOTE_SHARED_MACHINES`, on by default;
`services/remote_lanes.py`). Library jobs don't get a machine each: the team has one GPU machine
and one CPU machine (a "lane" each: a `remote_media_jobs` row with `state.lane`), started when there
is work and removed after `REMOTE_LANE_IDLE_SECONDS` (180) with nothing to do. A lane's machine
installs the worker once, then runs `worker.remote lane`: it reads its queue (`queue.json` beside
the jobs' folders, written only by the coordinator), runs each recording's stage as its own process
(the same `worker.remote stage …` a machine of its own runs), and reports in `lane.json` (what it
runs, what it finished, a check-in every 5 s). Each recording's progress, result and errors land in
its own folder as before, so its job reads them as before. The GPU takes one recording at a time,
the CPU machine `REMOTE_LANE_CPU_JOBS` (2). So several splits are a pipeline: the GPU machine
analyses recording 2 while the CPU machine makes recording 1's clip list. A machine lives at most
`REMOTE_LANE_MAX_SECONDS` (4 h; RunPod removes it then) and takes a recording only while it has a
stage's time limit left. A recording's process that dies without an error (killed for memory) fails
that recording only; a machine that stops checking in fails the recordings it was working on, and
recordings it never reached join a new machine. Cancel in the Library takes a recording out of the
queue, or stops its process. The Remote processing page doesn't list the lanes. With the setting off,
every recording gets machines of its own, one recording at a time, as before.
