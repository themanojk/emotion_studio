# Preparing and running voice training

Use the main `emotion_studio` checkout. These commands prepare and run one selected speaker at a time. They do not use the recording-processing GPU/CPU batch coordinator. The new finite job trains voice adapters; it does not train delivery/emotion controls or claim a held-out quality score.

## Before preparing

- Export the reviewed clips from the app into a private `voice-emotion` package containing `manifest.jsonl` and `audio/`.
- Selected clips must be eligible with approved rights, valid transcripts and SHA-256 checksums. Audio must be mono 24 kHz PCM16 WAV, 0.5–15 seconds per clip. Preparation checks every selected file; it does not silently skip bad clips.
- Pick one checked reference clip from that speaker, at most ten seconds, and confirm its transcript by listening. Use its canonical clip ID or displayed number.
- Create a private JSON file containing exactly three test sentences. Use texts expected to produce ten-to-thirty-second natural speech. Generated durations are checked before training starts; no padding or forced duration is used.
- Configure the root `.env`: Google ADC, RunPod key and an HF token authorized for IndicF5. The existing encrypted RunPod secrets must be configured. Never commit them.

The default is one pass, four clips per update and a checkpoint every 100 updates, plus a final checkpoint. Change epochs deliberately; more passes do not guarantee better voice quality. All selected eligible clips are used; there is no held-out evaluation in this mode.

## Prepare without allocating compute

From the repository root, replace the placeholders:

```sh
uv --directory backend run --env-file "$PWD/.env" python \
  ../experiments/indicf5-pilot/training_cli.py prepare \
  --package 'gs://voice-emotion/system_upload/tenants/1/exports/packages/YOUR_PACKAGE' \
  --speaker 'YOUR_SPEAKER_ID' \
  --reference 'YOUR_REFERENCE_CLIP_ID_OR_NUMBER' \
  --samples "$PWD/outputs/training-sample-texts.json" \
  --epochs 1 --batch-size 4 --checkpoint-every 100
```

Preparation validates the manifest and each WAV, records the source object generations, checks local disk space, then packages clips into archives of at most roughly 128 MiB. It uploads these archives and a verified source bundle into `GPU_POC/training/indicf5-pilot/`. This uses local storage, network and GCS storage/transfer, but **does not create a GPU pod**. Keep sufficient local space for both WAVs and archives; the command checks this before download.

The prepared summary reports clips, audio duration, update count and required disk. The local plan is `outputs/indicf5-pilot/launch.json`; preserve its cloud prefix for recovery. Preparing a new run archives the previous completed plan and leaves its cloud results intact. An active or unlaunched draft blocks replacement. Use `training_cli.py discard-draft` to discard an unlaunched draft explicitly.

## Open monitoring, then start

In one terminal:

```sh
make pilot-dashboard
```

Open http://127.0.0.1:5186. Keep this controller running while it owns compute. In another terminal:

```sh
uv --directory backend run --env-file "$PWD/.env" python \
  ../experiments/indicf5-pilot/training_cli.py launch \
  --gpu 'NVIDIA RTX PRO 4000 Blackwell'
```

This is the paid action. Launch checks model access and the current GPU quote against the existing USD 0.69/hour limit. Availability and price must be checked at launch; an advertised GPU is not a guaranteed allocation. Repeating launch cannot silently create another pod after an ambiguous request. The controller searches for the uniquely named existing pod to recover a lost creation response; it never submits another creation request automatically.

The worker installs and verifies the model, downloads the prepared archives, generates three baseline samples, trains the selected epochs, verifies checkpoint backups and produces three final samples. It exits after results are uploaded; the pod is configured to terminate on exit, and the controller reconciles release. It does not stay allocated for listening review.

There is no one-hour runtime cap in this mode. A separate **30-minute no-progress watchdog** stops a stalled worker, and dependency installation has a 30-minute timeout. These are stall protections, not a total spending cap. The dashboard Stop and release control can end a run early; only the last completed cloud checkpoint is recoverable.

## Recover a failed or stopped finite run

First ensure the previous pod has been released. Using the old run's exact cloud folder:

```sh
uv --directory backend run --env-file "$PWD/.env" python \
  ../experiments/indicf5-pilot/training_cli.py resume \
  --run 'gs://voice-emotion/GPU_POC/training/indicf5-pilot/YOUR_TRAINING_RUN'
```

Resume verifies the saved specification and looks for the newest complete adapter/optimizer pair. It downloads and hashes both artifacts and falls back if a newer pair is missing or corrupt. The worker also validates optimizer tensors and the update cursor when loading. Data, base model, container image, implementation fingerprint and optimizer settings must match. Use the source revision recorded with the original run if the training code has since changed.

Resume creates a **new prepared attempt**, preserving earlier outputs. Run the separate launch command when ready. There is no automatic paid retry. If the first checkpoint was never saved, there is nothing to resume; prepare a fresh job. Historical pilot modes are deliberately rejected by this recovery command.

## Checkpoints, results and limits

- Adapter weights and optimizer state are uploaded and read back for SHA-256 verification before a completion receipt is published. The latest pointer advances only after that receipt exists.
- Each attempt retains immutable checkpoint pairs and receipts. A resume never overwrites the original attempt. These are durable GCS backups, not an independent second-region backup or a configured bucket-retention policy.
- `result.json` indexes final samples, updates and checkpoints. Sample WAVs and JSON metadata record the reference checksum, text, seed and checkpoint. Before/after use the same reference and inference settings. Resumed attempts retain the original baseline in the source run and produce final samples in the new run.
- Interruptions can lose work since the last checkpoint (up to the configured interval). Network or authorization errors are reported rather than treated as corrupt checkpoints.
- Dataset validation was exercised with synthetic 15-hour metadata. Exact interruption/recovery was tested with synthetic tensors, and storage/launch/failure behavior with simulated providers. No 10–15-hour GPU run has been benchmarked; throughput, GPU memory fit and voice quality still require measurement on the actual export.

For a new dataset, prepare first and inspect the summary before launching. Do not infer training quality from waveform difference alone; listen to the same test sentences and check pronunciation and voice consistency.

## Training from the application

Open **Training** directly below **Remote processing** in the sidebar in the main application. Select a project,
select one or more recordings. All eligible reviewed clips and their annotations are resolved
into one shared-model training job, preserving each clip's confirmed speaker identity.
Use the same speaker ID for the same person across recordings; different people need different IDs.
The application selects one eligible reference clip per speaker and generates three matched
before/after samples for each. Speaker IDs preserve provenance; IndicF5 generation uses the
speaker's reference audio and transcript, not an ID-only voice selector. This path trains voice
adaptation; delivery tags are not learned as explicit emotion controls. Unprocessed recordings stay visible with a needs-review label.
Previously trained recordings remain selectable; preparing a new run preserves earlier results.
Filter recordings using All, Needs review (amber), Ready for training (blue), or Training done (green).
Each filter shows its total. Select all eligible includes every eligible speaker across every page of the
current filter, up to 100 recordings per run; Clear selection resets it. Recordings, training runs,
and checkpoints have separate pagination and totals.

1. Set passes and three comparison texts under training settings. The default is one pass.
2. Click **Prepare selected for training**. This validates files and stages verified bundles in
   private Cloud Storage without allocating compute. Storage traffic can incur normal storage fees.
3. Review the prepared job, selected clip counts per speaker and every reference audio/transcript.
4. Click **Start paid training** on its card. Progress and elapsed time update in the same page.
5. Saved, verified checkpoints appear in **Checkpoint library**, including voice, source recordings,
   input duration, training counter and storage path. Select checkpoints with a common reference speaker, choose that reference voice, enter test
   text, and explicitly choose **Cloud GPU · paid** or **This computer · CPU**.
6. A stopped/failed new run with verified checkpoints offers **Prepare checkpoint resume**. Review the recovered
   job and explicitly start it. No paid retry is automatic. Stop preserves verified cloud checkpoints.

The catalog endpoint is `GET /api/v1/training/checkpoints?project_id=<project-id>`; recordings and
jobs use `/api/v1/training/recordings` and `/api/v1/training/jobs` with the same project parameter.
`POST /api/v1/training/evaluations` accepts checkpoint IDs, `environment` (`local` or `cloud`), and
one to three texts. For shared-model checkpoints, also choose `speaker_id` as the reference voice
for the comparison; it must be present in every selected checkpoint. The checkpoint catalog lists
its included speakers, clip counts and durations. Checkpoints contain adapters, not a standalone replacement for the base model.
Input counts describe the selected dataset, not the number of clips already visited at a checkpoint.

Run the host coordinator alongside the API using `make training-worker`. Apply database migrations
first. It does not launch prepared training until the paid-start action is requested. The existing
recording-processing coordinator remains separate.

Local inference uses `EMOTION_CLIPS_TRAINING_LOCAL_PYTHON`, defaulting to `.venv-training/bin/python`.
Install the pinned pilot requirements plus Torch 2.8, torchaudio 2.8, NumPy 1.26.4, SoundFile 0.13.1,
Hugging Face Hub 0.36.0, google-cloud-storage 3.1.0, pydub 0.25.1, python-dotenv, requests and
pydantic-settings in that environment. No model runs during availability checks. The first explicit
local test downloads the pinned base model and requires disk space and several gigabytes of RAM.

Historical pilot artifacts can be registered once with `services.training_history.register_history`
under the intended tenant. Registration is idempotent and does not rewrite cloud files. Legacy
checkpoints support comparison; legacy training recovery uses the original CLI rather than the
new dataset-bound resume path.
