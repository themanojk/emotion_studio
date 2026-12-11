"""Generation-only comparison on the paused pod; never updates trainable weights."""
import hashlib
import json
import os
import random
import sys
from pathlib import Path

sys.path.insert(0, '/app')
os.environ['GOOGLE_APPLICATION_CREDENTIALS'] = '/workspace/pilot-job/adc.json'
os.environ['INDICF5_MODEL_DIR'] = '/workspace/indicf5-model'
os.environ['HF_HUB_ENABLE_HF_TRANSFER'] = '0'

import soundfile
import torch
from google.cloud import storage
from google.api_core.exceptions import NotFound
from safetensors import safe_open
from runner import gpu_model, digest
from trainer import BASE_SEED, install_adapters, restore


def main():
    root = Path('/workspace/pilot-job')
    spec = json.loads(Path('/app/job-spec.json').read_text())
    bucket = storage.Client().bucket(spec['bucket'])
    prefix = spec['output_prefix']
    if not prefix.startswith('GPU_POC/training/indicf5-pilot/'):
        raise ValueError('Unexpected output destination')
    state = {'status': 'running', 'step': 'Loading saved checkpoint for generation comparison',
             'checkpoint_update': 284, 'samples': [], 'sampling_steps': 32,
             'timing': 'reference_text_length_estimate', 'training_updates': 0}
    status_path = root / 'generation-comparison.json'
    def report():
        data = json.dumps(state, allow_nan=False)
        status_path.write_text(data)
        bucket.blob(prefix + '/generation-comparison.json').upload_from_string(
            data, content_type='application/json', timeout=30)
    def upload(path):
        name = str(path.relative_to(root)); blob = bucket.blob(prefix + '/' + name)
        sha = digest(path)
        try:
            blob.reload(timeout=20)
            if (blob.metadata or {}).get('sha256') == sha:
                return
            raise ValueError('Refusing to replace a different comparison artifact')
        except NotFound:
            pass
        blob.metadata = {'sha256': sha}; blob.cache_control = 'private, no-store'
        blob.upload_from_filename(str(path), if_generation_match=0, timeout=30, checksum='auto')
        blob.reload(timeout=20)
        if blob.size != path.stat().st_size or blob.metadata['sha256'] != sha:
            raise ValueError('Comparison upload verification failed')
    try:
        worker = json.loads(bucket.blob(prefix + '/progress.json').download_as_bytes(timeout=20))
        if not worker.get('awaiting_review') or worker.get('optimizer_updates') != 284:
            raise ValueError('Training must remain paused at the approved checkpoint')
        report()
        checkpoint, = (root / 'checkpoints').rglob('update-000284.safetensors')
        checkpoint_sha = digest(checkpoint)
        with safe_open(checkpoint, framework='pt') as handle:
            metadata = handle.metadata()
        model = gpu_model()
        parameters = install_adapters(model.cfm)
        if restore(checkpoint, parameters, metadata) != 284:
            raise ValueError('Unexpected checkpoint update')
        model.cfm.eval(); model.vocoder.eval()
        sample = model.cfm.sample
        def sample32(*args, **kwargs):
            kwargs['steps'] = 32
            return sample(*args, **kwargs)
        model.cfm.sample = sample32
        reference = next(r for r in spec['manifest']['samples'] if r['audio'] == 'clip-000696.wav')
        for index, text in enumerate(spec['sample_texts'], 1):
            state.update(step='Generating natural-timing comparison', completed=index-1, total=3)
            report()
            random.seed(BASE_SEED + index); torch.manual_seed(BASE_SEED + index)
            audio = model(text, root/'data'/reference['audio'], reference['text'], target_seconds=None)
            tensor = torch.as_tensor(audio)
            seconds = len(audio)/24000
            if not 10 <= seconds <= 30 or not torch.isfinite(tensor).all() or tensor.square().mean().sqrt() < .003:
                raise ValueError('Comparison sample failed duration or audio validation')
            path = root/'samples'/'comparison-update-284-natural32'/f'sample-{index}.wav'
            path.parent.mkdir(parents=True,exist_ok=True)
            soundfile.write(path,audio,24000,subtype='PCM_16')
            receipt = {'phase':'comparison-update-284-natural32','speaker_id':'src5-voice1',
                'sample':index,'path':str(path.relative_to(root)),'duration_seconds':seconds,
                'sha256':digest(path),'checkpoint_sha256':checkpoint_sha,'sampling_steps':32,
                'timing':'reference_text_length_estimate','requested_style':'neutral',
                'delivery_control_applied':False,'seed':BASE_SEED+index,'synthetic':True,
                'reference_sha256':reference['sha256'],'listening_review':'pending'}
            path.with_suffix('.json').write_text(json.dumps(receipt,allow_nan=False))
            upload(path); upload(path.with_suffix('.json'))
            state['samples'].append(receipt)
        if digest(checkpoint) != checkpoint_sha:
            raise ValueError('Checkpoint changed during comparison')
        state.update(status='completed',step='Comparison samples ready',completed=3,total=3)
        report()
    except Exception as exc:
        state.update(status='failed',error_type=type(exc).__name__)
        report()
        raise


if __name__ == '__main__':
    main()
