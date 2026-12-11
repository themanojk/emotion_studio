# Training and checkpoint evaluation in the application

The CLI pilot is retained, but application users select reviewed recordings on the separate Training page below Remote Processing.
Postgres owns jobs, immutable input snapshots and verified checkpoint references. One training job
uses one voice across any selected recordings; preparing validates and bundles media without a GPU.
Starting training and requesting cloud inference are separate, explicit paid actions.

A single host coordinator runs isolated preparation, launch, polling and local-inference operations.
The API never imports a model. Operations have recorded PIDs; cancellation verifies process ownership.
An uncertain provider launch is reconciled before another allocation is possible. Existing RunPod
price limits, exit cleanup and progress-stall handling remain in the audited runtime.

Checkpoint receipts enter the catalog only after both saved files pass integrity verification.
Historical pilot adapters are imported after checksum verification and tenant/source matching;
their legacy counters are labeled as saved training steps. Legacy optimizer files are cataloged
when present, but recovery remains through the original pilot tools. New jobs use explicit verified
resume preparation, followed by a separate paid start. Completed runs alone contribute trained tags.

Checkpoint tests accept catalog IDs, never arbitrary commands or model code. Local CPU and cloud GPU
use the same pinned model, reference and generation procedure. Local execution is opt-in and uses a
separate Python environment. Cloud access remains private; media routes verify tenant ownership.
