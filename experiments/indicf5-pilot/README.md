# IndicF5 pilot tools

These are the isolated tools used for the completed voice-adaptation pilot, checkpoint reviews,
and matched base-versus-adapter inference comparisons. They are experimental, separate from the
application worker, and do not run automatically when the app starts.

## Contents

- `trainer.py`, `runner.py`, `iterative.py`: separate speaker adapters, batched training,
  persistent AdamW state, checkpoint receipts and explicit review decisions.
- `cloud_runtime.py`, `bootstrap.py`, `install_models.py`: verified model-first setup,
  authenticated GCS artifacts, progress heartbeats and GPU measurements.
- `control.py`, `dashboard.html`: local launch/monitor/release controller and stable audio players.
- `prepare_inference_audit.py`, `inference_audit_run.py`: matched base/checkpoint comparisons
  using pinned official inference functions and an independently checked reference transcript.
- `generation_compare.py`: historical generation-only diagnostic for a paused checkpoint.
- `PROVENANCE.json`: source paths relative to the original POC repository and source hashes.

## Starting from the main project

Run `make pilot-dashboard` from the repository root for the local training/comparison page
(http://127.0.0.1:5186). Run `make remote-worker` for the recording batch coordinator,
`make api` for the API and `make web` for the main interface. All use this checkout and its
root `.env`; no separate Codex working copy is required. Starting the dashboard does not
prepare or launch a pod. The recording coordinator acts only on jobs explicitly started
from Remote processing; draft batches remain idle.

## Configuration and credentials

Use the repository `.env` (or `EMOTION_CLIPS_PILOT_ENV_FILE`). Set Google ADC through
`GOOGLE_APPLICATION_CREDENTIALS`, optionally `GOOGLE_CLOUD_PROJECT`, and configure
`EMOTION_CLIPS_RUNPOD_API_KEY` plus `EMOTION_CLIPS_HF_TOKEN` in the backend environment.
The Hugging Face account must have access to the gated IndicF5 model. Never commit keys.
RunPod secret names `emotion_remote_gcs_adc` and `emotion_remote_hf` must already exist.
The controller refreshes the configured HF secret on an explicit launch.

The default runtime directory is `outputs/indicf5-pilot`; override it with
`EMOTION_CLIPS_PILOT_OUTPUT_DIR`. Outputs, private manifests, model weights, audio, signed URLs,
and live launch state are intentionally absent from Git. Preserve them in private storage.
Use `training_cli.py` for a new export and selected speaker; see the [training guide](../../docs/indicf5-training.md). The older `control.py prepare` command remains specific to the historical pilot dataset.

Install the backend environment and provide `backend/src` on `PYTHONPATH` when invoking the
controller. Its `serve` action listens on loopback port 5186; `prepare` and `launch` are separate,
explicit actions. Historical `control.py prepare` requires the private `outputs/pilot-training-manifest.jsonl`,
`pilot-plan.json` (sample texts), and `base-image.json` (pinned image) in the runtime directory.
An existing launch plan is never silently replaced. The comparison preparer additionally needs
archived checkpoint receipts, pinned official source, and a verified reference plan.

The GPU bundle installs the pinned `requirements.txt` plus the cloud dependencies assembled by
`control.py`. A compatible CUDA/PyTorch image is required. No model execution is needed locally.

## Lifecycle and limits

The controller rejects unsupported GPU types and quotes above USD 0.69/hour. Initial pilots have
an hour deadline; iterative/comparison plans can explicitly disable that deadline. Review pauses
keep a pod allocated and billed. Use Stop and release to save artifacts and end compute charges.
The independent controller must remain running to reconcile failures and releases. Pods are also
configured to terminate on worker exit. Do not stop the controller while it owns paid compute.

New finite jobs support explicit, verified cloud recovery through `training_cli.py resume`. This prepares a new attempt without allocating compute; a separate launch is required. Historical pilot jobs remain on their original recovery workflow.
The dashboard proxies only the current job's listed audio artifacts; keep it on loopback.

## Validation

In a Torch-equipped test environment, run from this directory:

```sh
python -m unittest test_original_training test_pilot test_iterative test_model_setup -q
```

The three `test_review_controls` tests use the backend environment and `PYTHONPATH=../../backend/src`.
Tests use synthetic tensors and mocked providers, without real weights, audio training or paid pods.
The model download checks, reference selection and output receipts are validated again in the cloud.

See [observations and next experiment](../../docs/indicf5-pilot-observations.md).


## Local cleanup of existing training clips

`denoise_dataset.py` downloads only the selected speaker's generation-pinned WAVs using ADC,
checks their original SHA-256 values, and cleans them on the local CPU. It never creates a pod,
trains a model, or uploads/replaces source recordings. Use a private archived training job spec:

```sh
uv --directory backend run --env-file "$PWD/.env" python \
  ../experiments/indicf5-pilot/denoise_dataset.py \
  --spec "$PWD/outputs/indicf5-pilot/attempts/<training-job>/job-spec.json" \
  --output "$PWD/outputs/indicf5-pilot/denoised-zakir-v1" \
  --speaker src5-voice1 --workers 4
```

Install FFmpeg first. The accepted light filter is `afftdn=nr=10:nf=-40:tn=1:gs=8`.
Each cleaned PCM16 WAV keeps its source frame count and 24 kHz mono format. RMS matching is
limited by peak headroom; per-clip receipts report the resulting level change.

The output contains `originals/`, `cleaned/`, `receipts/`, `progress.json`, and `summary.json`.
`cleaned/manifest.json` preserves text, timestamps and labels, replaces the training checksum
with the derivative checksum, and records the original cloud object separately as provenance.
It is a local dataset manifest, not a ready-to-launch cloud job spec. The future training
experiment still needs to package these derivatives and bind them to the same training settings.

A rerun with the same source and FFmpeg version reuses only checksum-verified files. Different
recipes or inputs require a new output directory. A lock blocks simultaneous runs in one output
folder. After an abrupt process kill, inspect the process before removing a stale lock. An output
without a matching receipt is deliberately rejected instead of silently overwritten. Failed
clips are recorded in `errors.json`; no new training manifest is published unless all succeed.

Run `test_denoise_dataset` in the backend environment for synthetic audio, checksum, alignment,
and verified-resume coverage. Automated checks do not establish perceptual voice quality;
listen to representative cleaned clips before training on the derivatives.

## Cleaned-data comparison

`prepare_denoised_training.py` verifies the local derivative manifest against the original 1,134-clip Zakir dataset, then stages immutable, checksum-verified copies under `GPU_POC/training/indicf5-pilot/datasets/denoised-zakir-v1/`. It prepares the job without allocating compute. Existing source objects and checkpoint artifacts remain unchanged.

The `denoised_comparison` mode starts from the original base model, uses the original AdamW schedule and duration-bucket batch ordering, and stops after one pass (284 updates). Checkpoints and optimizer state are uploaded at 96, 192 and 284. It does not wait for listening review on a billable GPU. The controller releases compute on completion or failure. The user's removed one-hour timeout remains removed; the existing hourly price cap still applies.

For initialization, the original three baseline generations are replayed with the original raw reference before adapters are installed. The previous run did not save initial adapter tensors, so bit-identical initialization is not independently proven. This is a practical comparison, not a strict deterministic experiment.

After training, the original-data checkpoint and cleaned-data checkpoint each generate three matched test texts plus the exact verified reference sentence, using the same unchanged raw reference, seeds and official 32-step natural-timing inference. The first three samples must each exceed ten seconds; the fourth reproduces a roughly 9.7-second sentence. Both raw and loudness-matched outputs are retained. There is no held-out quality score; improvement must be assessed by listening.

Local checks: run Torch-dependent tests with the training environment and storage/controller tests with the backend environment. No real training or paid provider calls occur in those tests.
