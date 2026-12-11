# 0005: Finite, explicitly launched voice training with verified recovery

Status: accepted for the experimental IndicF5 worker.

The original pilot assumed a fixed dataset, required manual local recovery, and could leave the monitor waiting after a pod disappeared. Larger exports need reproducible inputs and durable recovery without silently allocating replacement compute.

New jobs select one speaker from an eligible export, validate every WAV and package immutable generation-pinned inputs before launch. A finite epoch schedule replaces the fixed clip count. Checkpoint receipts bind adapter weights and persistent AdamW state to the data, model, image, implementation and settings. Both objects are read back before a receipt is published. Recovery selects the newest verified pair and creates a separate attempt; launch remains explicit.

The worker exits after final samples and upload. A progress watchdog handles stalls without reintroducing the removed total-runtime cap. The controller reconciles missing pods into terminal state and preserves completion written during a provider check. Existing pilot modes and prior results remain unchanged.

This adds local staging storage and checkpoint readback traffic. It does not provide a quality guarantee, cross-region disaster recovery, automatic paid retries, multi-speaker adapters in one job or generic emotion-control training. Synthetic interruption tests prove cursor/optimizer recovery; real large-dataset performance must still be measured.
