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
The bucket and source export currently identify the pilot dataset in `control.py`; review them
before preparing a different dataset. This is not yet a generic training service.

Install the backend environment and provide `backend/src` on `PYTHONPATH` when invoking the
controller. Its `serve` action listens on loopback port 5186; `prepare` and `launch` are separate,
explicit actions. Preparation requires the private `outputs/pilot-training-manifest.jsonl`,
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

Checkpoint files include optimizer state, but automatic cloud training resume is not wired into
the entrypoint. A saved checkpoint must not be mistaken for an automatically resumable job.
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
