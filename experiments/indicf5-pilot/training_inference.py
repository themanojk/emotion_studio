"""Natural-timing official inference for finite training evaluation samples."""

import random
from pathlib import Path

import numpy as np
import soundfile as sf
import torch

from inference_audit_run import playback_audio
from runner import digest, write_json


def generate_samples(
    model, root, phase, group, references, texts, checkpoint_digest, progress, publish, device="cuda", minimum_seconds=10
):
    from official_infer import preprocess_ref_audio_text, infer_process

    reference = references[0]
    prepared, text = preprocess_ref_audio_text(
        str(root / "data" / reference["audio"]),
        reference["text"],
        show_info=lambda *_: None,
        device=device,
    )
    rows = []
    try:
        model.cfm.eval()
        model.vocoder.eval()
        for index, target in enumerate(texts, 1):
            progress(
                "Generating " + phase + " evaluation samples",
                completed=index - 1,
                total=len(texts),
            )
            random.seed(7934 + index)
            torch.manual_seed(7934 + index)
            with torch.inference_mode():
                audio, rate, _ = infer_process(
                    prepared,
                    text,
                    target,
                    model.cfm,
                    model.vocoder,
                    nfe_step=32,
                    cfg_strength=2.0,
                    sway_sampling_coef=-1.0,
                    speed=1.0,
                    fix_duration=None,
                    device=device,
                    show_info=lambda *_: None,
                )
            raw = np.asarray(audio, dtype=np.float32)
            if rate != 24000 or raw.ndim != 1 or not np.isfinite(raw).all():
                raise ValueError("Invalid evaluation output")
            audio = playback_audio(raw, official=True)
            if not minimum_seconds <= len(audio) / rate <= 30:
                raise ValueError(
                    "Evaluation text must generate a natural ten-to-thirty-second sample"
                )
            path = root / "samples" / phase / f"sample-{index}.wav"
            path.parent.mkdir(parents=True, exist_ok=True)
            sf.write(path, audio, rate, subtype="PCM_16")
            row = {
                "phase": phase,
                "display_label": "Before training (base model)"
                if phase == "before"
                else "After training (trained adapter)",
                "sample": index,
                "speaker_id": group,
                "path": path.relative_to(root).as_posix(),
                "sha256": digest(path),
                "duration_seconds": len(audio) / rate,
                "text": target,
                "checkpoint_sha256": checkpoint_digest,
                "reference_sha256": reference["sha256"],
                "seed": 7934 + index,
                "sampling_steps": 32,
                "timing": "natural",
                "synthetic": True,
                "requested_style": "neutral",
                "delivery_control_applied": False,
                "listening_review": "pending",
            }
            write_json(path.with_suffix(".json"), row)
            publish(path)
            publish(path.with_suffix(".json"))
            rows.append(row)
        return rows
    finally:
        Path(prepared).unlink(missing_ok=True)
