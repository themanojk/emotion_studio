"""Generation-only factorial comparison; never constructs an optimizer."""
import io
import json
import random
from pathlib import Path

import numpy as np
import soundfile as sf
import torch
from pydub import AudioSegment, silence
from safetensors import safe_open

from runner import digest, gpu_model, write_json
from trainer import BASE_SEED, install_adapters, restore


def playback_audio(audio, official=False):
    """Match playback loudness; official branch also uses official silence handling."""
    stream = io.BytesIO()
    sf.write(stream, audio, 24000, format='WAV', subtype='FLOAT')
    stream.seek(0)
    segment = AudioSegment.from_file(stream, format='wav')
    if official:
        parts = silence.split_on_silence(segment, min_silence_len=1000,
                                        silence_thresh=-50, keep_silence=500, seek_step=10)
        segment = sum(parts, AudioSegment.silent(duration=0))
    if not len(segment) or not np.isfinite(segment.dBFS):
        raise ValueError('Silent generated audio')
    segment = segment.apply_gain(-20.0 - segment.dBFS)
    return np.asarray(segment.get_array_of_samples(), dtype=np.float32) / (1 << (8 * segment.sample_width - 1))


def run(cloud):
    from official_infer import preprocess_ref_audio_text, infer_process
    from install_models import install
    root, spec = cloud.root, cloud.spec
    cloud.progress('Downloading and verifying IndicF5 model', training_updates=0)
    install(cloud.progress)
    cloud.progress('Loading IndicF5 for generation only', training_updates=0)
    model = gpu_model()
    cloud.prepare_data()
    reference, = spec['manifest']['samples']
    checkpoint = root / 'source-adapter.safetensors'
    cloud.progress('Verifying saved adapter checkpoint', training_updates=0)
    cloud.bucket.blob(spec['comparison']['checkpoint_object']).download_to_filename(str(checkpoint), timeout=60)
    if digest(checkpoint) != spec['comparison']['checkpoint_sha256']:
        raise ValueError('Checkpoint checksum mismatch')
    with safe_open(checkpoint, framework='pt') as handle:
        metadata = handle.metadata()
    reference_path = root / 'data' / reference['audio']
    if not reference['text'].strip():
        raise ValueError('Explicit reference transcript required; ASR is disabled')
    prepared_path, prepared_text = preprocess_ref_audio_text(
        str(reference_path), reference['text'], show_info=lambda *_: None, device='cuda')
    original_sample = model.cfm.sample
    def sample32(*args, **kwargs):
        kwargs['steps'] = 32
        return original_sample(*args, **kwargs)
    model.cfm.sample = sample32
    records = []
    paths = spec['comparison'].get('inference_paths', ['current', 'official'])
    if paths not in (['current', 'official'], ['official']):
        raise ValueError('Unsupported comparison matrix')
    total = 2 * len(paths) * len(spec['sample_texts'])
    try:
        for adaptation in ('base', 'checkpoint-284'):
            if adaptation != 'base':
                parameters = install_adapters(model.cfm)
                if restore(checkpoint, parameters, metadata) != 284:
                    raise ValueError('Unexpected checkpoint update')
            model.cfm.eval()
            model.vocoder.eval()
            for path_name in paths:
                for index, text in enumerate(spec['sample_texts'], 1):
                    cloud.progress('Generating ' + adaptation + ' / ' + path_name,
                                   completed=len(records), total=total, training_updates=0)
                    random.seed(BASE_SEED + index)
                    torch.manual_seed(BASE_SEED + index)
                    if path_name == 'official':
                        audio, rate, _ = infer_process(
                            prepared_path, prepared_text, text, model.cfm, model.vocoder,
                            nfe_step=32, cfg_strength=2.0, sway_sampling_coef=-1.0,
                            speed=1.0, fix_duration=None, device='cuda', show_info=lambda *_: None)
                        if rate != 24000:
                            raise ValueError('Unexpected sample rate')
                    else:
                        audio = model(text, reference_path, reference['text'], target_seconds=None)
                    raw = np.asarray(audio, dtype=np.float32)
                    if raw.ndim != 1 or not np.isfinite(raw).all() or not 1 <= len(raw)/24000 <= 30:
                        raise ValueError('Invalid raw sample')
                    audio = playback_audio(raw, official=path_name == 'official')
                    phase = adaptation + '-' + path_name + '-32'
                    destination = root / 'samples' / phase / f'sample-{index}.wav'
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    sf.write(destination, audio, 24000, subtype='PCM_16')
                    raw_path = root / 'raw-samples' / phase / destination.name
                    raw_path.parent.mkdir(parents=True, exist_ok=True)
                    sf.write(raw_path, raw, 24000, subtype='FLOAT')
                    record = {'phase': phase, 'speaker_id': 'Zakir reference', 'sample': index,
                        'duration_seconds': len(audio)/24000, 'path': str(destination.relative_to(root)),
                        'raw_path': str(raw_path.relative_to(root)), 'sha256': digest(destination),
                        'raw_sha256': digest(raw_path), 'seed': BASE_SEED+index, 'synthetic': True,
                        'requested_style': 'neutral', 'delivery_control_applied': False,
                        'sampling_steps': 32, 'timing': 'natural', 'training_updates': 0,
                        'reference_sha256': reference['sha256'], 'inference_path': path_name,
                        'checkpoint_sha256': digest(checkpoint) if adaptation != 'base' else None,
                        'text': text, 'playback_loudness_dbfs': -20,
                        'minimum_ten_seconds_met': len(audio)/24000 >= 10,
                        'listening_review': 'pending'}
                    write_json(destination.with_suffix('.json'), record)
                    cloud.publish(raw_path)
                    cloud.publish(destination)
                    cloud.publish(destination.with_suffix('.json'))
                    records.append(record)
        if digest(checkpoint) != spec['comparison']['checkpoint_sha256']:
            raise ValueError('Source checkpoint changed')
        write_json(root / 'result.json', {'status': 'completed', 'training_updates': 0,
            'samples': records, 'source_checkpoint_sha256': digest(checkpoint),
            'reference_transcript_independently_verified': bool(spec['comparison'].get('reference_transcript_user_verified')),
            'source_provenance': spec['comparison']['source_provenance']})
        cloud.publish(root / 'result.json')
        cloud.progress('Comparison saved; releasing GPU', completed=total, total=total, training_updates=0)
    finally:
        Path(prepared_path).unlink(missing_ok=True)
