"""GPU-only pilot: matched baselines, isolated speaker adapters and durable checkpoints."""
import hashlib
import json
import random
import time

import soundfile
import torch

from contracts import MODEL, REVISION
from model_loader import load_model
from pilot_data import SAMPLE_TARGET_SECONDS, group_samples, sample_binding, validate_sample_duration
from trainer import ADAPTER_FORMAT, BASE_SEED, install_adapters, restore, save, train_step
from delivery import SPEECH_STYLES, style_examples, style_metadata


def digest(path):
    value = hashlib.sha256()
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            value.update(chunk)
    return value.hexdigest()


def write_json(path, value):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False))
    temporary.replace(path)


def select_reference(rows):
    def score(row):
        seconds = row['duration_ms'] / 1000
        speed = len(row['text'].split()) / seconds
        return (not (4.5 <= seconds <= 7 and 1.3 <= speed <= 3.6), abs(seconds - 6), row['audio'])
    return min(rows, key=score)


def comparison_references(rows):
    references = []
    for style in ('neutral', 'speaker_smiling', 'speaker_laughing_words'):
        candidates = [row for row in rows if style in row.get('delivery_labels', [])]
        chosen = dict(select_reference(candidates or rows))
        chosen['requested_style'] = style
        chosen['matching_reference_available'] = bool(candidates)
        references.append(chosen)
    return references


def audio_pair(root, row):
    from f5_tts.model.utils import convert_char_to_pinyin
    path = root / 'data' / row['audio']
    if digest(path) != row['sha256']:
        raise ValueError('Training audio checksum mismatch')
    with soundfile.SoundFile(path) as handle:
        if handle.samplerate != 24000 or handle.channels != 1 or handle.subtype != 'PCM_16':
            raise ValueError('Unsupported training audio format')
        samples = handle.read(dtype='float32')
    audio = torch.from_numpy(samples.copy()).unsqueeze(0)
    if (not torch.isfinite(audio).all() or audio.square().mean().sqrt() < 0.003
            or abs(audio.shape[-1] / 24 - row['duration_ms']) > 2):
        raise ValueError('Training audio is invalid or does not match its declared duration')
    if 'crop_start_seconds' in row:
        start = round(row['crop_start_seconds'] * 24000)
        end = round(row['crop_end_seconds'] * 24000)
        if not 0 <= start < end <= audio.shape[-1] or end - start < 12000:
            raise ValueError('Invalid aligned delivery crop')
        audio = audio[:, start:end]
    return audio.to('cuda'), convert_char_to_pinyin([row['text']])


def gpu_model():
    model = load_model()
    model.cfm.to('cuda')
    model.vocoder.to('cuda')
    return model


def adapter_metadata(manifest_digest, speaker_id):
    return {'format': ADAPTER_FORMAT, 'base_revision': REVISION,
            'dataset_sha256': manifest_digest, 'speaker_id': speaker_id,
            'training_policy': 'all_clips_one_pass_batch4_bf16_sgd_1e-4_v2'}


def batch_pair(root, rows):
    pairs = [audio_pair(root, row) for row in rows]
    lengths = torch.tensor([audio.shape[-1] // 256 + 1 for audio, _ in pairs], device='cuda')
    waves = torch.nn.utils.rnn.pad_sequence([audio.squeeze(0) for audio, _ in pairs], batch_first=True)
    return waves, [tokens[0] for _, tokens in pairs], lengths


def latest_checkpoint(root, group, total):
    directory = root / 'checkpoints' / group
    directory.mkdir(parents=True, exist_ok=True)
    found = []
    for path in directory.glob('step-*.safetensors'):
        step = int(path.stem.removeprefix('step-'))
        if not 1 <= step <= total:
            raise ValueError('Checkpoint step is outside the selected dataset')
        found.append((step, path))
    return max(found, default=(0, None))


def render(model, root, reference, text, destination, seed):
    random.seed(seed)
    torch.manual_seed(seed)
    model.cfm.eval()
    audio = model(text, root / 'data' / reference['audio'], reference['text'],
                  target_seconds=SAMPLE_TARGET_SECONDS)
    samples = torch.as_tensor(audio)
    if (samples.ndim != 1 or not torch.isfinite(samples).all()
            or samples.numel() == 0 or samples.square().mean().sqrt() < 0.003):
        raise ValueError('Generated sample is silent or invalid')
    validate_sample_duration(samples.numel() / 24000)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix('.tmp')
    soundfile.write(temporary, audio, 24000, format='WAV', subtype='PCM_16')
    temporary.replace(destination)
    return samples.numel() / 24000


def generate_samples(model, root, phase, group, references, texts, checkpoint_digest, progress, publish,
                     activate=None):
    results = []
    for index, text in enumerate(texts, 1):
        reference = references[index - 1]
        control = activate(reference['requested_style']) if activate else False
        path = root / 'samples' / phase / f'{group}-{index}.wav'
        receipt = path.with_suffix('.json')
        binding = sample_binding(reference, text, checkpoint_digest)
        previous = json.loads(receipt.read_text()) if receipt.exists() else None
        if previous and previous.get('binding') == binding and path.exists():
            if digest(path) != previous['sha256']:
                raise ValueError('Saved sample checksum mismatch')
            result = previous
            validate_sample_duration(result['duration_seconds'])
        else:
            progress('Generating ' + phase + ' samples', speaker_id=reference['speaker_id'],
                     completed=index - 1, total=len(texts))
            seconds = render(model, root, reference, text, path, BASE_SEED + index)
            result = {'phase': phase, 'speaker_id': reference['speaker_id'], 'sample': index,
                      'duration_seconds': seconds, 'path': str(path.relative_to(root)),
                      'sha256': digest(path), 'binding': binding, 'prompt_index': index,
                      'seed': BASE_SEED + index, 'synthetic': True, 'listening_review': 'pending',
                      'requested_style': reference['requested_style'],
                      'matching_reference_available': reference['matching_reference_available'],
                      'delivery_control_applied': control}
            write_json(receipt, result)
        publish(path)
        publish(receipt)
        results.append(result)
    return results


def adapt_speaker(model, root, group, rows, manifest_digest, offset, total, progress, publish):
    parameters = install_adapters(model.cfm)
    metadata = adapter_metadata(manifest_digest, rows[0]['speaker_id'])
    step, checkpoint = latest_checkpoint(root, group, len(rows))
    if checkpoint and restore(checkpoint, parameters, metadata) != step:
        raise ValueError('Checkpoint filename and metadata disagree')
    for begin in range(step, len(rows), 4):
        batch = rows[begin:begin + 4]
        index = begin + len(batch)
        random.seed(BASE_SEED + index)
        torch.manual_seed(BASE_SEED + index)
        audio, tokens, lengths = batch_pair(root, batch)
        loss = train_step(model.cfm, parameters, audio, tokens, lens=lengths)
        progress('Training', completed=offset + index, total=total,
                 speaker_id=rows[0]['speaker_id'], speaker_completed=index, speaker_total=len(rows), loss=loss,
                 batch_size=len(batch))
        if index % 24 == 0 or index == len(rows):
            checkpoint = root / 'checkpoints' / group / f'step-{index:06d}.safetensors'
            save(checkpoint, parameters, metadata, index)
            publish(checkpoint)
    if checkpoint is None:
        raise ValueError('Training produced no checkpoint')
    return checkpoint


def adapt_deliveries(root, group, rows, base_checkpoint, manifest_digest, progress, publish):
    """Train separate selectable style adapters from the completed speaker adapter."""
    base_metadata = adapter_metadata(manifest_digest, rows[0]['speaker_id'])
    available = {}
    for label in SPEECH_STYLES:
        examples = style_examples(rows, label)
        if not examples:
            continue
        model = gpu_model()
        parameters = install_adapters(model.cfm)
        restore(base_checkpoint, parameters, base_metadata)
        metadata = style_metadata(base_metadata, digest(base_checkpoint), label, examples)
        checkpoint = root / 'checkpoints' / group / f'delivery-{label}.safetensors'
        if checkpoint.exists():
            if restore(checkpoint, parameters, metadata) != len(examples):
                raise ValueError('Incomplete delivery checkpoint')
        else:
            for step, example in enumerate(examples, 1):
                random.seed(BASE_SEED + step)
                torch.manual_seed(BASE_SEED + step)
                audio, tokens = audio_pair(root, example)
                loss = train_step(model.cfm, parameters, audio, tokens)
                progress('Training delivery control', speaker_id=rows[0]['speaker_id'],
                         delivery=label, completed=step, total=len(examples), loss=loss)
            save(checkpoint, parameters, metadata, len(examples))
        publish(checkpoint)
        available[label] = {'path': checkpoint, 'metadata': metadata, 'examples': len(examples),
                            'sha256': digest(checkpoint)}
        del model, parameters
        torch.cuda.empty_cache()
    return available


def run(root, progress, publish, prepare_data=None):
    """Run only after external provisioning enforces its billing deadline."""
    if not torch.cuda.is_available():
        raise ValueError('GPU required; local audio training is disabled')
    if not torch.cuda.is_bf16_supported():
        raise ValueError('This pilot requires a GPU with BF16 support')
    progress('Loading and validating IndicF5 on GPU')
    model = gpu_model()
    if prepare_data is not None:
        prepare_data()
    manifest_path = root / 'data' / 'manifest.json'
    manifest = json.loads(manifest_path.read_text())
    if (manifest.get('model'), manifest.get('revision'), manifest.get('language')) != (MODEL, REVISION, 'hi-IN'):
        raise ValueError('Unexpected base model or language')
    if manifest.get('training_policy') != 'all_clips':
        raise ValueError('This pilot requires the explicitly selected all-clips policy')
    texts = json.loads((root / 'sample-prompts.json').read_text())
    if len(texts) != 3 or any(not isinstance(t, str) or not t.strip() for t in texts):
        raise ValueError('Three evaluation texts are required')
    groups = group_samples(manifest['samples'], train_all=True)
    # Similar lengths reduce padding work; the order stays stable across checkpoint resumes.
    groups = {key: sorted(rows, key=lambda row: (row['duration_ms'], row['audio']))
              for key, rows in groups.items()}
    total = sum(len(rows) for rows in groups.values())
    references = {key: comparison_references(rows) for key, rows in groups.items()}
    manifest_digest = digest(manifest_path)
    summary = {'base_model': MODEL, 'base_revision': REVISION, 'dataset_sha256': manifest_digest,
               'training_policy': 'all_clips', 'held_out_evaluation': False, 'clips': total,
               'samples': [], 'checkpoints': [], 'training_completed': 0,
               'checkpoint_kind': 'speaker_adapters_requiring_pinned_base', 'speakers': {}}
    progress('Baseline model ready', completed=0, total=total)
    for key, reference in references.items():
        summary['samples'] += generate_samples(model, root, 'before', key, reference, texts,
                                               REVISION, progress, publish)
    del model
    torch.cuda.empty_cache()
    offset = 0
    for key, rows in groups.items():
        progress('Loading speaker model', speaker_id=rows[0]['speaker_id'], completed=offset, total=total)
        model = gpu_model()
        started = time.monotonic()
        checkpoint = adapt_speaker(model, root, key, rows, manifest_digest, offset, total, progress, publish)
        summary['speakers'][key] = {'speaker_id': rows[0]['speaker_id'], 'clips': len(rows),
                                   'training_seconds': time.monotonic() - started,
                                   'reference_audio': [r['audio'] for r in references[key]]}
        del model
        torch.cuda.empty_cache()
        styles = adapt_deliveries(root, key, rows, checkpoint, manifest_digest, progress, publish)
        for label, entry in styles.items():
            summary['checkpoints'].append({'path': str(entry['path'].relative_to(root)),
                                           'sha256': entry['sha256'], 'delivery': label,
                                           'speaker_id': rows[0]['speaker_id'],
                                           'aligned_examples': entry['examples'], 'experimental': True})
        progress('Reloading saved checkpoint', speaker_id=rows[0]['speaker_id'])
        model = gpu_model()
        parameters = install_adapters(model.cfm)
        if restore(checkpoint, parameters, adapter_metadata(manifest_digest, rows[0]['speaker_id'])) != len(rows):
            raise ValueError('Saved checkpoint is incomplete')
        summary['checkpoints'].append({'path': str(checkpoint.relative_to(root)),
                                       'sha256': digest(checkpoint), 'speaker_id': rows[0]['speaker_id']})
        def activate(label):
            if label in styles:
                entry = styles[label]
                restore(entry['path'], parameters, entry['metadata'])
                return True
            restore(checkpoint, parameters, adapter_metadata(manifest_digest, rows[0]['speaker_id']))
            return False
        binding = hashlib.sha256(json.dumps([digest(checkpoint),
                    {label: entry['sha256'] for label, entry in styles.items()}], sort_keys=True).encode()).hexdigest()
        summary['samples'] += generate_samples(model, root, 'after', key, references[key], texts,
                                               binding, progress, publish, activate=activate)
        offset += len(rows)
        summary['training_completed'] = offset
        write_json(root / 'result.json', summary)
        publish(root / 'result.json')
        del model, parameters
        torch.cuda.empty_cache()
    summary['status'] = 'completed'
    write_json(root / 'result.json', summary)
    publish(root / 'result.json')
    progress('Completed', completed=total, total=total)
    return summary
