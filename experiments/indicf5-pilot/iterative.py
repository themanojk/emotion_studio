"""Zakir-only AdamW training with durable state and explicit checkpoint reviews."""
import copy
import json
import math
import random
import tempfile
from pathlib import Path

import torch

from contracts import MODEL, REVISION
from pilot_data import group_samples
from runner import (adapter_metadata, batch_pair, digest, generate_samples, gpu_model,
                    select_reference, write_json)
from trainer import BASE_SEED, install_adapters, restore, save, train_step


def epoch_batches(rows, epoch, batch_size=4, seed=BASE_SEED):
    # Shuffle small duration buckets and the resulting batches while retaining all rows.
    rng = random.Random(seed + epoch)
    ordered = sorted(rows, key=lambda r: (r['duration_ms'], r['audio']))
    batches = []
    for offset in range(0, len(ordered), batch_size * 8):
        bucket = ordered[offset:offset + batch_size * 8]
        rng.shuffle(bucket)
        batches.extend(bucket[i:i + batch_size] for i in range(0, len(bucket), batch_size))
    rng.shuffle(batches)
    return batches


def learning_rate(update, config):
    warmup = config['warmup_updates']
    if update <= warmup:
        return config['learning_rate'] * update / warmup
    return config['learning_rate'] * math.sqrt(warmup / update)


def checkpoint_positions(batch_count, every):
    return sorted(set(range(every, batch_count + 1, every)) | {batch_count})


def save_state(path, optimizer, metadata, update, epoch, batch, losses, checkpoint):
    # A separate receipt, uploaded last, commits the adapter/state pair.
    value = {'optimizer': optimizer.state_dict(), 'metadata': metadata,
             'update': update, 'epoch': epoch, 'batch': batch, 'losses': losses,
             'adapter_sha256': digest(checkpoint)}
    with tempfile.TemporaryDirectory(dir=path.parent) as directory:
        temp = Path(directory) / 'state.pt'
        torch.save(value, temp)
        path.hardlink_to(temp)


def restore_state(path, checkpoint, parameters, optimizer, metadata):
    value = torch.load(path, map_location='cpu', weights_only=True)
    if value['metadata'] != metadata or value['adapter_sha256'] != digest(checkpoint):
        raise ValueError('Training state does not match the checkpoint')
    if restore(checkpoint, parameters, metadata) != value['update']:
        raise ValueError('Training state update mismatch')
    optimizer.load_state_dict(value['optimizer'])
    return value


def run_iterative(root, spec, progress, publish, prepare_data, review, finish=None):
    config = spec['training']
    bounded = config.get('mode') == 'denoised_comparison'
    if bounded and (config.get('passes') != 1 or config.get('review_each_checkpoint') is not False or finish is None):
        raise ValueError('Denoised comparison requires one pass, automatic completion and final evaluation')
    if not torch.cuda.is_available() or not torch.cuda.is_bf16_supported():
        raise ValueError('CUDA with BF16 support is required')
    rows = spec['manifest']['samples']
    groups = group_samples(rows, train_all=True)
    if len(groups) != 1 or any(r['speaker_id'] != 'src5-voice1' for r in rows):
        raise ValueError('Only the confirmed Zakir speaker may enter this run')
    if len(rows) != 1134 or config['batch_size'] != 4 or config['checkpoint_every'] != 96:
        raise ValueError('Unexpected authorized training configuration')
    group = next(iter(groups))
    progress('Loading and validating IndicF5 on GPU')
    model = gpu_model()
    prepare_data()
    manifest_sha = digest(root / 'data' / 'manifest.json')
    texts = spec['sample_texts']
    if len(texts) != 3:
        raise ValueError('Three comparison texts are required')
    # The user identified this exact reference as Zakir. Keep it fixed across comparisons.
    reference = spec.get('initialization_reference') or next(r for r in rows if r['audio'] == 'clip-000696.wav')
    references = [dict(reference, requested_style='neutral', matching_reference_available=True)] * 3
    summary = {'status': 'running', 'base_model': MODEL, 'base_revision': REVISION,
               'speaker_name': 'Zakir Khan', 'speaker_id': 'src5-voice1', 'clips': len(rows),
               'configuration': config, 'samples': [], 'checkpoints': [], 'updates': 0,
               'held_out_evaluation': False, 'listening_review': 'pending'}
    summary['samples'] += generate_samples(model, root, 'before', group, references, texts,
                                           REVISION, progress, publish)
    parameters = install_adapters(model.cfm)
    metadata = adapter_metadata(manifest_sha, 'src5-voice1')
    metadata['training_policy'] = 'reviewed_adamw_batch4_warmup_inverse_sqrt_v1'
    metadata['optimizer_config'] = json.dumps(config, sort_keys=True)
    optimizer = torch.optim.AdamW(parameters.values(), lr=config['learning_rate'],
                                  weight_decay=config['weight_decay'])
    initial = {k: v.detach().clone() for k, v in parameters.items()}
    update, epoch, losses = 0, 0, []
    directory = root / 'checkpoints' / group
    directory.mkdir(parents=True, exist_ok=True)
    while True:
        epoch += 1
        batches = epoch_batches(rows, epoch)
        positions = checkpoint_positions(len(batches), config['checkpoint_every'])
        for batch_index, batch in enumerate(batches, 1):
            update += 1
            random.seed(BASE_SEED + update)
            torch.manual_seed(BASE_SEED + update)
            for parameter_group in optimizer.param_groups:
                parameter_group['lr'] = learning_rate(update, config)
            audio, tokens, lengths = batch_pair(root, batch)
            loss = train_step(model.cfm, parameters, audio, tokens, lens=lengths, optimizer=optimizer)
            losses.append({'update': update, 'epoch': epoch, 'loss': loss,
                           'learning_rate': optimizer.param_groups[0]['lr']})
            progress('Training Zakir voice', completed=batch_index, total=len(batches),
                     epoch=epoch, optimizer_updates=update, loss=loss,
                     learning_rate=optimizer.param_groups[0]['lr'],
                     checkpoint_count=len(summary['checkpoints']), batch_size=len(batch))
            del audio, tokens, lengths
            if batch_index not in positions:
                continue
            checkpoint = directory / f'update-{update:06d}.safetensors'
            state_path = checkpoint.with_suffix('.state.pt')
            receipt_path = checkpoint.with_suffix('.json')
            save(checkpoint, parameters, metadata, update)
            save_state(state_path, optimizer, metadata, update, epoch, batch_index, losses, checkpoint)
            receipt = {'update': update, 'epoch': epoch, 'batch': batch_index,
                'path': str(checkpoint.relative_to(root)), 'sha256': digest(checkpoint),
                'state_path': str(state_path.relative_to(root)), 'state_sha256': digest(state_path),
                'last_loss': loss, 'mean_recent_loss': sum(x['loss'] for x in losses[-32:]) / min(32, len(losses)),
                'adapter_delta_norm': math.sqrt(sum(float((v.detach() - initial[k]).square().sum())
                                                     for k, v in parameters.items()))}
            write_json(receipt_path, receipt)
            publish(checkpoint); publish(state_path); publish(receipt_path)
            # Verify the saved weights load before presenting their samples.
            if restore(checkpoint, parameters, metadata) != update:
                raise ValueError('Checkpoint verification failed')
            phase = f'pass-{epoch}-update-{update}'
            if not bounded:
                summary['samples'] += generate_samples(model, root, phase, group, references, texts,
                                                       digest(checkpoint), progress, publish)
            summary['checkpoints'].append(receipt)
            summary.update(status='running' if bounded else 'awaiting_review', updates=update, epoch=epoch)
            write_json(root / 'result.json', summary); publish(root / 'result.json')
            if bounded:
                continue
            decision = review(f'update-{update:06d}', epoch, update, len(summary['checkpoints']))
            if decision == 'stop':
                summary.update(status='stopped', listening_review='user_stopped')
                write_json(root / 'result.json', summary); publish(root / 'result.json')
                return 'stopped'
            summary['status'] = 'running'

        if bounded:
            summary['samples'] += finish(model, parameters, metadata, checkpoint)
            summary.update(status='completed', updates=update, epoch=epoch)
            write_json(root / 'result.json', summary); publish(root / 'result.json')
            return 'completed'
