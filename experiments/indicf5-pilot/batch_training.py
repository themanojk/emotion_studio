"""Finite, single-speaker AdamW training with durable recovery and no paid review wait."""

import random

import torch

from checkpoint_store import commit, fetch_verified_pair
from iterative import epoch_batches, learning_rate, save_state, restore_state
from runner import adapter_metadata, batch_pair, digest, gpu_model, write_json
from training_inference import generate_samples
from trainer import install_adapters, restore, save
from training_contract import training_binding, validate_manifest


def finite_optimizer(optimizer, update):
    for group in optimizer.param_groups:
        for parameter in group["params"]:
            state = optimizer.state.get(parameter, {})
            if not {"step", "exp_avg", "exp_avg_sq"} <= set(state):
                raise ValueError("Incomplete optimizer checkpoint")
            if float(state["step"]) != update:
                raise ValueError("Optimizer step disagrees with training cursor")
            for name in ("exp_avg", "exp_avg_sq"):
                if state[name].shape != parameter.shape:
                    raise ValueError("Optimizer tensor shape mismatch")
            for value in state.values():
                if torch.is_tensor(value) and not bool(torch.isfinite(value).all()):
                    raise ValueError("Nonfinite optimizer state")


def checkpoint_due(update, total, every):
    return update % every == 0 or update == total


def run(cloud):
    from trainer import train_step

    spec = cloud.spec
    config = spec["training"]["optimizer"]
    summary = validate_manifest(spec["manifest"], config)
    binding = training_binding(spec)
    if binding != spec["binding"]:
        raise ValueError("Training specification fingerprint mismatch")
    if not torch.cuda.is_available() or not torch.cuda.is_bf16_supported():
        raise ValueError("CUDA BF16 support is required")
    cloud.progress("Loading and validating IndicF5 on GPU")
    model = gpu_model()
    cloud.prepare_data()
    random.seed(config["seed"])
    torch.manual_seed(config["seed"])
    parameters = install_adapters(model.cfm)
    metadata = adapter_metadata(binding, summary["speaker_id"])
    metadata.update(training_policy="finite_adamw_v1", training_binding=binding)
    optimizer = torch.optim.AdamW(
        parameters.values(),
        lr=config["learning_rate"],
        weight_decay=config["weight_decay"],
    )
    update = 0
    losses = []
    receipts = []
    resume = spec.get("resume")
    if resume:
        cloud.progress("Verifying and restoring checkpoint and optimizer")
        paths = fetch_verified_pair(
            cloud.bucket,
            resume["prefix"],
            resume["receipt"],
            binding,
            cloud.root / "resume",
        )
        state = restore_state(
            paths["optimizer"], paths["adapter"], parameters, optimizer, metadata
        )
        update = state["update"]
        losses = state["losses"]
        receipt = resume["receipt"]
        if (
            update != receipt["update"]
            or state["epoch"] != receipt["epoch"]
            or state["batch"] != receipt["batch"]
            or update
            != (state["epoch"] - 1) * summary["updates_per_epoch"] + state["batch"]
            or not 0 < update <= summary["total_updates"]
        ):
            raise ValueError("Checkpoint training cursor mismatch")
        finite_optimizer(optimizer, update)
    reference = next(
        r
        for r in spec["manifest"]["samples"]
        if r["clip_id"] == spec["reference_clip_id"]
    )
    references = [
        dict(reference, requested_style="neutral", matching_reference_available=True)
    ] * len(spec["sample_texts"])
    result = {
        "status": "running",
        "binding": binding,
        "dataset_summary": summary,
        "updates": update,
        "checkpoints": receipts,
        "samples": [],
        "resumed_from": resume,
        "held_out_evaluation": False,
    }
    if not resume:
        result["samples"] += generate_samples(
            model,
            cloud.root,
            "before",
            summary["speaker_id"],
            references,
            spec["sample_texts"],
            spec["manifest"]["revision"],
            cloud.progress,
            cloud.publish,
        )
    checkpoint = paths["adapter"] if resume else None
    directory = cloud.root / "checkpoints"
    directory.mkdir(exist_ok=True)
    for epoch in range(1, config["epochs"] + 1):
        # Seed is explicit in this mode; old pilot ordering is preserved in iterative.py.
        batches = epoch_batches(
            spec["manifest"]["samples"],
            epoch,
            config["batch_size"],
            seed=config["seed"],
        )
        for batch_index, batch in enumerate(batches, 1):
            target = (epoch - 1) * len(batches) + batch_index
            if target <= update:
                continue
            random.seed(config["seed"] + target)
            torch.manual_seed(config["seed"] + target)
            for group in optimizer.param_groups:
                group["lr"] = learning_rate(target, config)
            audio, tokens, lengths = batch_pair(cloud.root, batch)
            loss = train_step(
                model.cfm, parameters, audio, tokens, lens=lengths, optimizer=optimizer
            )
            del audio, tokens, lengths
            update = target
            losses.append(
                {
                    "update": update,
                    "epoch": epoch,
                    "loss": loss,
                    "learning_rate": optimizer.param_groups[0]["lr"],
                }
            )
            cloud.progress(
                "Training selected voice",
                completed=update,
                total=summary["total_updates"],
                epoch=epoch,
                optimizer_updates=update,
                loss=loss,
                batch_size=len(batch),
                checkpoint_count=len(receipts),
            )
            if not checkpoint_due(
                update, summary["total_updates"], config["checkpoint_every"]
            ):
                continue
            cloud.progress(
                "Saving and verifying checkpoint backup", optimizer_updates=update
            )
            checkpoint = directory / f"update-{update:08d}.safetensors"
            state_path = checkpoint.with_suffix(".state.pt")
            save(checkpoint, parameters, metadata, update)
            save_state(
                state_path,
                optimizer,
                metadata,
                update,
                epoch,
                batch_index,
                losses,
                checkpoint,
            )
            receipt = commit(
                cloud, checkpoint, state_path, binding, update, epoch, batch_index, loss
            )
            if restore(checkpoint, parameters, metadata) != update:
                raise ValueError("Saved checkpoint failed reload")
            receipts.append(receipt)
            result.update(updates=update)
            write_json(cloud.root / "result.json", result)
            cloud.publish(cloud.root / "result.json")
    if checkpoint is None:
        raise ValueError("Training produced no checkpoint")
    result["samples"] += generate_samples(
        model,
        cloud.root,
        "after",
        summary["speaker_id"],
        references,
        spec["sample_texts"],
        digest(checkpoint),
        cloud.progress,
        cloud.publish,
    )
    result.update(status="completed", updates=update)
    write_json(cloud.root / "result.json", result)
    cloud.publish(cloud.root / "result.json")
    cloud.progress(
        "Training and samples verified; releasing GPU",
        completed=update,
        total=summary["total_updates"],
        optimizer_updates=update,
        checkpoint_count=len(receipts),
    )
    return "completed"
