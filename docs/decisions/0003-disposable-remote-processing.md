# 0003 — Durable coordinator with disposable GPU and CPU stages

Keep job state and ownership in Postgres on a host outside the paid pods. Store generation-pinned
inputs and immutable handoff artifacts in private GCS. Explicit user start queues a job; preparation
does not allocate compute. Verify the GPU handoff and terminate its pod before creating the CPU pod.

Direct installation on a public image avoids requiring a private registry for the proof of concept.
An allowlisted, hashed source bundle and locked dependencies make the installation reviewable.
Credential references resolve through encrypted RunPod Secrets; no coordinator credentials enter pods.
Installation time is paid, so setup and worker checkpoints share a timed dashboard timeline.

Use deterministic pod names and persist launch intent before POST. Retry only definitive capacity
rejections within the approved model/price list. Unknown outcomes require reconciliation, avoiding
accidental duplicate paid allocations. Provider stopAt and coordinator cleanup provide complementary
limits; storage cleanup still requires a functioning coordinator.

Retain ordinary diarization and overlap data instead of treating exclusive diarization as proof of
single-speaker audio. Preserve uncertain events for review. Machine outputs never set reviewed fields.
