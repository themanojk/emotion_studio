# Shared GPU and CPU stages for recording batches

A prepared batch freezes up to 50 tenant/project-scoped recording jobs and source generations.
Only its parent can launch compute. One GPU pod installs dependencies once and processes every
recording sequentially, then the coordinator verifies results and confirms pod deletion. One CPU
pod subsequently processes the batch with parallel clip cutters, Vosk processes and eight bounded
upload threads. Models remain cached on the CPU persistent volume. Models may be loaded into memory
again between recordings; package installation is performed once per stage.

A batch shares the existing stage timeout and hourly caps: selecting more recordings does not
multiply or reset its time limit. The initial implementation uses sequential stages to avoid billing
an idle CPU while GPU analysis runs. Batches do not automatically start; preparing and reprocessing
are free draft operations. Do not launch a new paid run without informing the operator.

The existing remote job JSON state owns batch membership, preserving compatibility with existing
jobs and avoiding a database migration. Tenant row locking serializes allocation across coordinators.
Children cannot launch independently. Completed stage results and clip IDs survive retries; an
explicit reprocess creates new output storage without altering previously reviewed data.

Remote output now includes contract-validated `annotations/<clip-id>.json` and `manifest.jsonl`.
These use the existing Aayam annotation schema. They reference the actual 16 kHz mono PCM16 clip,
not an invented 24 kHz or native-rate archive. Native archive is null. Automatic words and event
windows are clip-relative; speakers, language verification, quality judgments, human review and
training eligibility remain unreviewed. This is candidate export, not an approved training package.
