# IndicF5 pilot observations and next experiment

Status: the latest comparison completed and its GPU was released. No denoised-data training has
started. Listening judgments below are the operator's feedback, not an automated quality score.

## What was tested

- The export contains 1,311 clips, approximately 97 minutes: 1,134 clips / 85 minutes for the
  operator-confirmed first speaker, and 177 clips / 12 minutes for the second speaker.
- The initial pilot used every clip in one pass, separate speaker adapters, and batches of up to
  four. That produced 284 updates for the first speaker and 45 for the second. The 58 saved
  checkpoint files were snapshots, not 58 passes. The first comparison showed little change.
- The first-speaker retry used persistent AdamW state and review points at updates 96, 192 and
  284. All 1,134 clips were covered by the end of the pass. Adapter weights and optimizer state
  changed and were finite; this establishes that training occurred, not that quality improved.
- The operator heard some identity improvement but robotic delivery. Natural duration and
  32 sampling steps, replacing fixed 15-second / 16-step generation, did not resolve that alone.
- A matched comparison tested original versus adapted weights through both our generation path
  and the pinned official path. No single inference difference was proven to explain the issue.
- A different 9.73-second reference was selected and its transcript was checked word-for-word by
  the operator. Both original and adapted models then generated the exact same sentence.
  These samples were about 9.675 seconds and felt closer to the operator. Same-sentence matching
  does not establish performance on unseen text or prove the adapter beats the original model.
- A separate lightly denoised reference was created without changing the original, sample rate,
  frame count or intended pitch/speed. Its level was matched to the original. The operator accepted
  this example. It has not yet been used for generation or training.

## Remaining uncertainties

Noise may affect the comparison, but it has not been established as the main cause. A short,
verified reference and identical text make listening comparisons easier, but do not measure
speaker similarity objectively. All clips were used for training at the operator's request, so
there is no held-out audio evaluation. The sparse smiling/laughing labels do not demonstrate
reliable emotion control. The current adapters train query/value projections in four of 22 blocks.

## Next proposed batch: controlled denoising experiment

1. Keep all original audio and create separate cleaned copies of the same 1,134 first-speaker clips.
2. Preserve transcript alignment, duration and sample rate; record original and derivative checksums.
   Check for silence, clipping, changed length and obvious voice damage. Do not silently drop clips.
3. Start from the same base model and adapter initialization, using the same batch order, seeds,
   AdamW schedule and batch size. Run one full pass (284 updates). Do not continue the existing
   checkpoint, which would confound denoising with extra training.
4. Save checkpoints and optimizer state at the same review positions. Generate final comparisons
   using the same verified raw reference, text, seed and official inference settings for both the
   raw-trained and cleaned-trained checkpoints. Include the exact sentence and unseen sentences.
5. Upload verified artifacts and release the GPU before listening review. Evaluate identity,
   natural rhythm, pronunciation and artifacts separately. Adopt cleanup only if it improves the
   results without damaging speech.

The accepted cleanup uses FFmpeg `afftdn=nr=10:nf=-40:tn=1:gs=8`, followed by level matching and
peak limiting. It is CPU processing; bounded parallel CPU workers are the first implementation
choice. A neural GPU denoiser would be a separate change requiring another listening comparison.
The proposed experiment is not implemented or executed by this publication.

## Completed cleaned-data comparison — 11 December 2026

The approved run used all 1,134 Zakir clips (85.26 minutes) as separate, lightly denoised derivatives. Original media and the previous checkpoint were preserved. One AdamW pass completed 284 updates and saved adapter plus optimizer checkpoints at updates 96, 192 and 284. The GPU was confirmed deleted after uploads.

Measured wall-clock timings: training-clip transfer and verification 202.89 seconds; initialization baseline generation 22.70 seconds; training including checkpoint saves 47.26 seconds; original-data comparison generation/upload 52.56 seconds; cleaned-data comparison generation/upload 53.70 seconds. Total launch-attempt-to-confirmed-release time was 441.05 seconds (7m21s). At $0.57/hour, estimated compute was $0.0698; this is not an invoice and excludes storage and transfer charges.

Eight matched comparison samples are saved: four using the original-data checkpoint and four using the cleaned-data checkpoint. Both use the same unchanged, user-verified raw reference, texts, seeds and official 32-step natural-timing inference. Main sample durations are 12.021, 11.968 and 12.235 seconds; the fourth repeats the verified sentence and is 9.675 seconds. Three initialization baseline files are retained separately, giving eleven generated files in total. All eight comparison WAVs and all three adapter/optimizer pairs were downloaded and checksum-verified locally.

Results: `GPU_POC/training/indicf5-pilot/emotion-indicf5-denoised-1f3e236383` in the private `voice-emotion` bucket. Local files and the machine-readable verification report are in ignored `outputs/indicf5-pilot/denoised-training-result/`.

Quality remains pending user listening review. Cleaner source audio and successful training do not establish improved voice similarity or naturalness. No held-out evaluation was performed. The earlier run did not preserve initialization tensors, so replaying its initialization procedure is not proof of bit-identical starting adapters. Do not start another run automatically based on these results.
