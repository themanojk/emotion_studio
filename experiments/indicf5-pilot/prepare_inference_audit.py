"""Publish a separate, generation-only job while preserving the stopped training run."""
import ast
import hashlib
import io
import json
import shutil
import tarfile
import uuid

from control import OUTPUT, HERE, BUCKET, SOURCE_REVISION, client, now, write, RunPod


def official_module(source):
    names = {'chunk_text', 'remove_silence_edges', 'preprocess_ref_audio_text',
             'infer_process', 'infer_batch_process'}
    tree = ast.parse(source)
    functions = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    if {node.name for node in functions} != names:
        raise ValueError('Official inference function set changed')
    header = '''import hashlib, re, tempfile
import numpy as np
import torch, torchaudio, tqdm
from pydub import AudioSegment, silence
from f5_tts.model.utils import convert_char_to_pinyin
device = 'cuda'
target_sample_rate = 24000
hop_length = 256
mel_spec_type = 'vocos'
target_rms = 0.1
cross_fade_duration = 0.15
nfe_step = 32
cfg_strength = 2.0
sway_sampling_coef = -1.0
speed = 1.0
fix_duration = None
_ref_audio_cache = {}
def transcribe(*args, **kwargs):
    raise ValueError('ASR disabled: an explicit reference transcript is required')
'''
    code = header + '\n\n' + '\n\n'.join(ast.get_source_segment(source, node) for node in functions)
    copied = {node.name: node for node in ast.parse(code).body
              if isinstance(node, ast.FunctionDef) and node.name in names}
    if any(ast.dump(node, include_attributes=False) != ast.dump(copied[node.name], include_attributes=False)
           for node in functions):
        raise ValueError('Official function body changed during extraction')
    compile(code, 'official_infer.py', 'exec')
    return code.encode()


def prepare(reference_plan=None):
    old = json.loads((OUTPUT / 'launch.json').read_text())
    if not old.get('ended_at') or RunPod().get(old['pod_id']) is not None:
        raise ValueError('Previous pod must be confirmed released')
    bucket = client().bucket(BUCKET)
    data = bucket.blob(old['prefix'] + '/worker.tar.gz').download_as_bytes(timeout=60)
    if hashlib.sha256(data).hexdigest() != old['bundle_sha256']:
        raise ValueError('Previous bundle checksum mismatch')
    with tarfile.open(fileobj=io.BytesIO(data), mode='r:gz') as archive:
        files = {member.name: archive.extractfile(member).read()
                 for member in archive.getmembers() if member.isfile()}
    spec = json.loads(files['job-spec.json'])
    pending = json.loads(reference_plan.read_text()) if reference_plan else None
    if pending and not pending.get('transcript_user_verified'):
        raise ValueError('Reference transcript needs the requested listening check')
    reference = pending['reference'] if pending else next(r for r in spec['manifest']['samples'] if r['audio'] == 'clip-000696.wav')
    receipt = json.loads((OUTPUT / 'official-inference-audit/checkpoint-receipt.json').read_text())
    name = 'emotion-indicf5-inference-' + uuid.uuid4().hex[:10]
    prefix = 'GPU_POC/training/indicf5-pilot/' + name
    source = (OUTPUT / 'official-inference-audit/utils_infer.py').read_text()
    spec.update(output_prefix=prefix, display_title='Zakir voice · inference comparison',
                training={'mode': 'inference_comparison', 'time_limit_removed_by_user': True})
    spec['manifest']['samples'] = [reference]
    spec['comparison'] = {'checkpoint_object': old['prefix'] + '/' + receipt['path'],
        'checkpoint_sha256': receipt['sha256'], 'source_training_job': old['name'],
        'source_provenance': {'revision': SOURCE_REVISION,
            'utils_infer_sha256': hashlib.sha256(source.encode()).hexdigest(),
            'functions': 'Unchanged official function bodies; unrelated ASR/download/plotting imports excluded'}}
    if pending:
        spec['comparison'] = {**pending['comparison'], 'inference_paths': ['official'],
            'reference_transcript_user_verified': True, 'reference_reviewed_at': pending['reviewed_at'],
            'reference_audio_quality_user_verified': False}
        spec['display_title'] = 'Zakir voice · verified second reference'
        spec['sample_texts'] = pending['sample_texts']
        if pending.get('same_sentence'):
            if spec['sample_texts'] != [reference['text']]:
                raise ValueError('Same-sentence comparison must use the verified transcript verbatim')
            spec['comparison']['same_sentence'] = True
            spec['display_title'] = 'Zakir voice · same sentence comparison'
    files['official_infer.py'] = official_module(source)
    files['inference_audit_run.py'] = (HERE / 'inference_audit_run.py').read_bytes()
    runtime = (HERE / 'cloud_runtime.py').read_text()
    start = runtime.index('            from runner import run\n')
    end = runtime.index("            self.progress('Stopped with checkpoints", start)
    runtime = runtime[:start] + (
        '            from inference_audit_run import run\n'
        '            run(self)\n'
        "            outcome = 'completed'\n") + runtime[end:]
    files['cloud_runtime.py'] = runtime.encode()
    files['requirements.txt'] += b'\npydub==0.25.1\n'
    files['job-spec.json'] = json.dumps(spec, ensure_ascii=False).encode()
    for filename, content in files.items():
        if filename.endswith('.py'):
            compile(content, filename, 'exec')
    archive_buffer = io.BytesIO()
    with tarfile.open(fileobj=archive_buffer, mode='w:gz') as archive:
        for filename, content in files.items():
            info = tarfile.TarInfo(filename); info.size = len(content); info.mode = 0o600
            archive.addfile(info, io.BytesIO(content))
    bundle = archive_buffer.getvalue()
    sha = hashlib.sha256(bundle).hexdigest()
    blob = bucket.blob(prefix + '/worker.tar.gz')
    blob.metadata = {'sha256': sha}
    blob.upload_from_string(bundle, if_generation_match=0, timeout=60, checksum='auto')
    if hashlib.sha256(blob.download_as_bytes(timeout=60)).hexdigest() != sha:
        raise ValueError('Uploaded comparison bundle verification failed')
    if pending:
        reference_path = 'references/verified-second-reference.wav'
        bucket.copy_blob(bucket.blob(reference['gcs_object'], generation=reference['generation']),
                         bucket, new_name=prefix+'/'+reference_path,
                         if_generation_match=0, if_source_generation_match=reference['generation'])
        reference_record = {'path': reference_path, 'sha256': reference['sha256'],
            'duration_seconds': reference['duration_ms']/1000, 'synthetic': False, 'is_reference': True,
            'phase': 'verified-second-reference', 'speaker_id': 'src5-voice1', 'sample': 0,
            'requested_style': 'original recording', 'transcript_user_verified': True,
            'text': reference['text']}
        bucket.blob(prefix+'/generation-comparison.json').upload_from_string(json.dumps({
            'status': 'completed', 'step': 'Second reference transcript verified by you',
            'samples': [reference_record]}), content_type='application/json', if_generation_match=0)
    preserved = OUTPUT / 'attempts' / old['name']
    preserved.mkdir(parents=True, exist_ok=True)
    for filename in ('launch.json', 'status.json', 'job-spec.json', 'worker.tar.gz'):
        if (OUTPUT / filename).exists():
            shutil.copy2(OUTPUT / filename, preserved / filename)
    (OUTPUT / 'worker.tar.gz').write_bytes(bundle)
    write(OUTPUT / 'job-spec.json', spec)
    plan = {'name': name, 'prefix': prefix, 'bundle_sha256': sha, 'image': old['image'],
        'status': 'prepared', 'clips': 1, 'created_at': now(), 'training': spec['training'],
        'display_title': spec['display_title'], 'source_training_job': old['name']}
    write(OUTPUT / 'launch.json', plan)
    write(OUTPUT / 'status.json', {'status': 'prepared', 'display_title': spec['display_title'],
        'training': spec['training'], 'provider': {}, 'step': 'Verified comparison bundle; GPU not started'})
    print(json.dumps({'status': 'prepared', 'reference_clips': 1, 'samples': (2 if pending else 4)*len(spec['sample_texts']), 'training_updates': 0}))


if __name__ == '__main__':
    prepare()
