"""Local pilot controller: publish, explicitly launch, monitor and terminate owned compute."""
import argparse
import fcntl
from contextlib import contextmanager
import hashlib
import io
import json
import os
import re
import tarfile
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

import requests
from dotenv import dotenv_values
from google.cloud import storage
from google.api_core.exceptions import NotFound
from google.api_core.exceptions import PreconditionFailed
from emotion_clips.core.runpod import RunPod, RunPodError

HERE = Path(__file__).resolve().parent
WORKSPACE = HERE.parents[1]
OUTPUT = Path(os.environ.get('EMOTION_CLIPS_PILOT_OUTPUT_DIR', WORKSPACE / 'outputs/indicf5-pilot'))
MAIN_ENV = Path(os.environ.get('EMOTION_CLIPS_PILOT_ENV_FILE', WORKSPACE / '.env'))
BUCKET = 'voice-emotion'
INPUT = 'system_upload/tenants/1/exports/packages/littra-default-eligible-rec5-2026-12-10-135547'
REVISION = 'fb652a96e508091045890dae5bb99fe511facbcf'
SOURCE_REVISION = '13f7c4d627cc10111aea8fe9c0039462cacacdc7'


def now():
    return datetime.now(timezone.utc).isoformat()


def write(path, value):
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False))
    temp.replace(path)


def client():
    values = dotenv_values(MAIN_ENV)
    credential_path = values.get('GOOGLE_APPLICATION_CREDENTIALS')
    if credential_path:
        os.environ['GOOGLE_APPLICATION_CREDENTIALS'] = credential_path
    return storage.Client(project=os.environ.get('GOOGLE_CLOUD_PROJECT') or values.get('GOOGLE_CLOUD_PROJECT'))


def read_cloud(bucket, name):
    try:
        return json.loads(bucket.blob(name).download_as_bytes(timeout=20))
    except NotFound:
        return None


def prepare(speaker_id=None, iterative=False):
    from pilot_data import group_samples
    from delivery import style_examples, SPEECH_STYLES
    if (OUTPUT / 'launch.json').exists():
        raise ValueError('An existing pilot plan must be reviewed before replacing it')
    cloud = client()
    objects = {b.name: b for b in cloud.list_blobs(BUCKET, prefix=INPUT + '/audio/')}
    source = [json.loads(line) for line in (WORKSPACE / 'outputs/pilot-training-manifest.jsonl').read_text().splitlines()]
    samples = []
    for index, row in enumerate(source):
        if speaker_id is not None and row['speaker']['speaker_id'] != speaker_id:
            continue
        if not row['review']['training_eligible'] or row['rights']['status'] != 'approved':
            raise ValueError('Source package contains ineligible media')
        obj = INPUT + '/' + row['audio']['path']
        blob = objects[obj]
        samples.append({'audio': f'clip-{index:06d}.wav', 'clip_id': row['clip_id'],
            'gcs_object': obj, 'generation': int(blob.generation), 'sha256': row['audio']['sha256'],
            'speaker_id': row['speaker']['speaker_id'], 'text': row['transcript']['verbatim_text'],
            'duration_ms': round(row['audio']['duration_seconds'] * 1000), 'split': 'train',
            'delivery_labels': [s['label'] for s in row['delivery']['reviewed_spans']],
            'delivery_spans': row['delivery']['reviewed_spans'], 'words': row['transcript']['words']})
    groups = group_samples(samples, train_all=True)
    styles = {rows[0]['speaker_id']: {label: len(style_examples(rows, label)) for label in SPEECH_STYLES}
              for rows in groups.values()}
    job_name = 'emotion-indicf5-pilot-' + uuid.uuid4().hex[:10]
    prefix = 'GPU_POC/training/indicf5-pilot/' + job_name
    spec = {'bucket': BUCKET, 'input_prefix': INPUT, 'output_prefix': prefix,
        'manifest': {'model': 'ai4bharat/IndicF5', 'revision': REVISION, 'language': 'hi-IN',
                     'training_policy': 'all_clips', 'samples': samples},
        'sample_texts': json.loads((OUTPUT / 'pilot-plan.json').read_text())['sample_texts']}
    if iterative:
        if speaker_id != 'src5-voice1' or len(samples) != 1134:
            raise ValueError('Iterative pilot must contain all confirmed Zakir clips')
        spec['training'] = {'mode': 'iterative', 'speaker_id': speaker_id,
            'speaker_name': 'Zakir Khan', 'passes': None, 'batch_size': 4,
            'learning_rate': 1e-4, 'warmup_updates': 30,
            'checkpoint_every': 96, 'weight_decay': 0.01,
            'review_each_checkpoint': True, 'time_limit_removed_by_user': True}
    spec['display_title'] = 'Zakir Khan · iterative training' if iterative else 'IndicF5 pilot'
    write(OUTPUT / 'job-spec.json', spec)
    dependencies = (HERE / 'requirements.txt').read_text() + '\n' + '\n'.join([
        'numpy==1.26.4', 'soundfile==0.13.1', 'huggingface-hub==0.36.0', 'google-cloud-storage==3.1.0']) + '\n'
    files = {name: (HERE / name).read_bytes() for name in ['contracts.py', 'model_loader.py', 'trainer.py',
        'runner.py', 'delivery.py', 'pilot_data.py', 'cloud_runtime.py', 'install_models.py', 'iterative.py']}
    files['requirements.txt'] = dependencies.encode()
    files['job-spec.json'] = (OUTPUT / 'job-spec.json').read_bytes()
    for name in ['cfm.py', 'modules.py', 'utils.py', 'backbones/dit.py']:
        url = f'https://raw.githubusercontent.com/AI4Bharat/IndicF5/{SOURCE_REVISION}/f5_tts/model/{name}'
        response = requests.get(url, timeout=30)
        response.raise_for_status()
        files['f5_tts/model/' + name] = response.content
    files['f5_tts/__init__.py'] = b''
    files['f5_tts/model/backbones/__init__.py'] = b''
    files['f5_tts/model/__init__.py'] = b'from .cfm import CFM\nfrom .backbones.dit import DiT\n'
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode='w:gz') as output:
        for name, content in files.items():
            info = tarfile.TarInfo(name); info.size = len(content); info.mode = 0o600
            output.addfile(info, io.BytesIO(content))
    data = archive.getvalue()
    if len(data) > 20 * 1024 * 1024:
        raise ValueError('Source bundle exceeds limit')
    sha = hashlib.sha256(data).hexdigest()
    path = OUTPUT / 'worker.tar.gz'; path.write_bytes(data)
    blob = cloud.bucket(BUCKET).blob(prefix + '/worker.tar.gz')
    blob.metadata = {'sha256': sha}
    blob.upload_from_filename(str(path), if_generation_match=0, timeout=120, checksum='auto')
    blob.reload(timeout=30)
    if blob.size != len(data) or blob.metadata['sha256'] != sha:
        raise ValueError('Bundle upload verification failed')
    plan = {'name': job_name, 'prefix': prefix, 'bundle_sha256': sha,
            'image': json.loads((OUTPUT / 'base-image.json').read_text())['image'],
            'status': 'prepared', 'styles': styles, 'clips': len(samples), 'created_at': now()}
    plan['display_title'] = spec['display_title']
    plan['training'] = spec.get('training')
    write(OUTPUT / 'launch.json', plan)
    write(OUTPUT / 'status.json', {'status': 'Prepared', 'step': 'Deployment verified; GPU not started',
          'provider': {}, 'output_console': f'https://console.cloud.google.com/storage/browser/{BUCKET}/{prefix}'})
    print(json.dumps({'status': 'prepared', 'clips': len(samples), 'style_examples': styles}))


@contextmanager
def operation_lock():
    OUTPUT.mkdir(parents=True, exist_ok=True)
    with (OUTPUT / 'operation.lock').open('a') as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('Another preparation or launch is in progress') from None
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def launch(gpu_id='NVIDIA A40'):
    with operation_lock():
        return _launch(gpu_id)


def _launch(gpu_id='NVIDIA A40'):
    if gpu_id not in {'NVIDIA A40', 'NVIDIA RTX A6000', 'NVIDIA L4',
                      'NVIDIA RTX PRO 4000 Blackwell', 'NVIDIA RTX PRO 4500 Blackwell'}:
        raise ValueError('GPU is outside the user-approved choices')
    plan = json.loads((OUTPUT / 'launch.json').read_text())
    if plan.get('attempted_at') or plan['status'] not in {'prepared', 'GPU unavailable'}:
        raise ValueError('Launch already attempted; reconcile before retrying')
    provider = RunPod()
    if provider.find(plan['name']):
        raise ValueError('Matching pod already exists')
    catalog = provider.request('GET', '/catalog/gpus?include=AVAILABILITY&product=POD')['gpus']
    candidates = [g for g in catalog if g['id'] == gpu_id
        and g.get('secure')
        and g.get('price', {}).get('secure', 999) <= .69]
    if not candidates:
        plan['status'] = 'GPU unavailable'
        write(OUTPUT / 'launch.json', plan)
        raise ValueError('The requested GPU quote is unavailable within the price cap')
    chosen = min(candidates, key=lambda g: g['price']['secure'])
    cloud = client(); bucket = cloud.bucket(BUCKET)
    # The user explicitly approved replacing the configured HF token and using encrypted RunPod secrets.
    token_values = dotenv_values(MAIN_ENV)
    token = token_values.get('EMOTION_CLIPS_HF_TOKEN') or token_values.get('HF_TOKEN')
    if (plan.get('training') or {}).get('mode') == 'finite_training':
        if not token:
            raise ValueError('Hugging Face token is missing; no pod was allocated')
        response = requests.head(
            f'https://huggingface.co/ai4bharat/IndicF5/resolve/{REVISION}/model.safetensors',
            headers={'Authorization': 'Bearer ' + token}, allow_redirects=True, timeout=30)
        if response.status_code != 200:
            raise ValueError('IndicF5 weight access preflight failed; no pod was allocated')
    secrets = provider.request('GET', '/account/secrets')['secrets']
    secret = next(item for item in secrets if item['name'] == 'emotion_remote_hf')
    provider.request('PATCH', '/account/secrets/' + secret['id'], {'value': token})
    expiry = timedelta(hours=2)
    bundle_url = bucket.blob(plan['prefix'] + '/worker.tar.gz').generate_signed_url(version='v4', expiration=expiry)
    progress_url = bucket.blob(plan['prefix'] + '/bootstrap.json').generate_signed_url(
        version='v4', expiration=expiry, method='PUT', content_type='application/json')
    manual_review = bool((plan.get('training') or {}).get('time_limit_removed_by_user'))
    deadline = None if manual_review else datetime.now(timezone.utc) + timedelta(hours=1)
    payload = {'name': plan['name'], 'image': plan['image'], 'cloud': 'SECURE', 'disk': plan.get('disk_gb', 40),
        'entrypoint': ['python', '-c', (HERE / 'bootstrap.py').read_text()], 'cmd': [], 'ports': [],
        'restarts': {'policy': 'NEVER', 'terminateOnExit': True},
        'gpu': {'id': chosen['id'], 'count': 1, 'minCudaVersion': '12.8', 'minRamPerGpu': 31},
        'env': {'PILOT_BUNDLE_URL': bundle_url, 'PILOT_BUNDLE_SHA256': plan['bundle_sha256'],
                'PILOT_BOOTSTRAP_PROGRESS_URL': progress_url,
                'PILOT_ADC_JSON': '{{ RUNPOD_SECRET_emotion_remote_gcs_adc }}',
                'HF_TOKEN': '{{ RUNPOD_SECRET_emotion_remote_hf }}',
                'HF_HUB_DISABLE_TELEMETRY': '1', 'HF_HUB_ENABLE_HF_TRANSFER': '0',
                'OMP_NUM_THREADS': '4'}}
    if (plan.get('training') or {}).get('mode') == 'finite_training':
        payload['env']['PILOT_PROGRESS_TIMEOUT_SECONDS'] = str(plan['training']['progress_timeout_seconds'])
    if deadline:
        payload['stopAt'] = deadline.isoformat()
    plan.update(status='launching', attempted_at=now(), gpu=chosen['id'], hourly_usd=chosen['price']['secure'],
                stop_at=deadline.isoformat() if deadline else None)
    write(OUTPUT / 'launch.json', plan)
    try:
        pod = provider.create(payload)
    except RunPodError as exc:
        if exc.capacity:
            plan.setdefault('rejected_attempts', []).append(plan['attempted_at'])
            plan.update(status='GPU unavailable', attempted_at=None)
            write(OUTPUT / 'launch.json', plan)
        raise
    plan['pod_id'] = pod['id']; write(OUTPUT / 'launch.json', plan)
    if pod.get('cost', 999) > .69 or (deadline and not pod.get('stopAt')):
        provider.terminate(pod['id'], plan['name'])
        raise ValueError('Pod failed price or automatic-stop verification and was released')
    plan.update(status='running', hourly_usd=pod['cost'])
    write(OUTPUT / 'launch.json', plan)
    print(json.dumps({'status': 'allocated', 'gpu': plan['gpu'], 'hourly_usd': plan['hourly_usd'],
                      'automatic_stop_verified': bool(deadline), 'review_required': bool((plan.get('training') or {}).get('review_each_checkpoint'))}))


def monitor():
    provider, cloud = RunPod(), client()
    while True:
        try:
            path = OUTPUT / 'launch.json'
            if not path.exists():
                time.sleep(5); continue
            plan = json.loads(path.read_text())
            bucket = cloud.bucket(BUCKET)
            worker = read_cloud(bucket, plan['prefix'] + '/progress.json')
            boot = read_cloud(bucket, plan['prefix'] + '/bootstrap.json')
            comparison = read_cloud(bucket, plan['prefix'] + '/generation-comparison.json')
            pod = provider.get(plan['pod_id']) if plan.get('pod_id') else None
            if plan.get('attempted_at') and not plan.get('pod_id') and not plan.get('ended_at'):
                # Creation may have succeeded even when its HTTP response was lost.
                pod = provider.find(plan['name'])
                if pod:
                    plan.update(pod_id=pod['id'], status='running')
                    if pod.get('cost', 999) > .69 or (plan.get('stop_at') and not pod.get('stopAt')):
                        plan['failure_reason'] = 'Recovered allocation failed price or stop verification'
                        provider.terminate(pod['id'], plan['name'])
                        pod = provider.get(pod['id'])
                    else:
                        plan['hourly_usd'] = pod['cost']
                    write(path, plan)
            if plan.get('pod_id') and pod is None and not plan.get('ended_at'):
                # Re-read after the provider check: completion may have landed during that request.
                worker = read_cloud(bucket, plan['prefix'] + '/progress.json') or worker
                boot = read_cloud(bucket, plan['prefix'] + '/bootstrap.json') or boot
            stop_request = read_cloud(bucket, plan['prefix'] + '/control/stop.json') if plan.get('training') else None
            terminal = (worker or {}).get('status') in {'completed', 'failed', 'stopped'} or (boot or {}).get('status') == 'failed'
            expired = bool(plan.get('stop_at')) and datetime.now(timezone.utc) >= datetime.fromisoformat(plan['stop_at'])
            if pod and (terminal or pod.get('status') == 'EXITED' or expired or stop_request):
                provider.terminate(pod['id'], plan['name'])
                pod = provider.get(pod['id'])
            absent_long_enough = bool(plan.get('attempted_at')) and (datetime.now(timezone.utc) - datetime.fromisoformat(plan['attempted_at'])).total_seconds() > 120
            if plan.get('pod_id') and pod is None and not plan.get('ended_at') and (terminal or stop_request or expired or absent_long_enough):
                final_status = 'stopped' if stop_request or expired else (worker or {}).get('status')
                if final_status not in {'completed', 'failed', 'stopped'}:
                    final_status = 'failed'
                    plan['failure_reason'] = 'Pod exited or disappeared before completion; resume from a verified checkpoint'
                plan.update(ended_at=now(), status=final_status)
                write(path, plan)
            state = {'status': plan['status'], 'display_title': plan.get('display_title', 'IndicF5 pilot'),
                'training': plan.get('training'), 'dataset_summary': plan.get('dataset_summary'),
                'error': plan.get('failure_reason'), 'worker': worker, 'bootstrap': boot,
                'comparison': comparison,
                'provider': {'id': plan.get('pod_id'), 'gpu': plan.get('gpu'),
                    'hourly_usd': plan.get('hourly_usd'), 'started_at': plan.get('attempted_at'),
                    'ended_at': plan.get('ended_at'), 'stop_at': plan.get('stop_at'),
                    'status': pod.get('status') if pod else None},
                'output_console': f'https://console.cloud.google.com/storage/browser/{BUCKET}/{plan["prefix"]}'}
            if plan.get('pod_id') and pod is None and not plan.get('ended_at'):
                state['status'] = 'Pod absent; checking saved outputs'
            write(OUTPUT / 'status.json', state)
        except Exception as exc:
            print('Monitoring check failed: ' + type(exc).__name__, flush=True)
        time.sleep(10)


def decide(data):
    plan = json.loads((OUTPUT / 'launch.json').read_text())
    if data.get('job_name') != plan['name'] or plan.get('ended_at') or not plan.get('training'):
        raise ValueError('Decision does not match the active iterative run')
    action = data.get('action')
    bucket = client().bucket(BUCKET)
    if action == 'stop':
        key = 'stop'
    elif action == 'continue':
        if (read_cloud(bucket, plan['prefix'] + '/generation-comparison.json') or {}).get('status') == 'running':
            raise ValueError('Wait for the generation comparison to finish')
        key = data.get('review_key', '')
        if not isinstance(key, str) or not re.fullmatch(r'update-[0-9]{6,}', key):
            raise ValueError('Invalid review key')
        worker = read_cloud(bucket, plan['prefix'] + '/progress.json') or {}
        if not worker.get('awaiting_review') or worker.get('review_key') != key:
            raise ValueError('Checkpoint is not awaiting this review')
    else:
        raise ValueError('Unknown review action')
    value = {'action': action, 'review_key': key, 'job_name': plan['name'], 'decided_at': now()}
    blob = bucket.blob(plan['prefix'] + '/control/' + key + '.json')
    try:
        blob.upload_from_string(json.dumps(value), content_type='application/json',
                                if_generation_match=0, timeout=20)
    except PreconditionFailed:
        previous = json.loads(blob.download_as_bytes(timeout=20))
        if previous.get('action') != action:
            raise ValueError('This checkpoint already has a different decision')


class Dashboard(BaseHTTPRequestHandler):
    def do_POST(self):
        if (self.path != '/decision' or self.headers.get('X-Pilot-Control') != '1'
                or self.headers.get('Origin') != 'http://127.0.0.1:5186'):
            self.send_error(403); return
        try:
            size = int(self.headers.get('Content-Length', '0'))
            if not 0 < size <= 2048:
                raise ValueError('Invalid decision size')
            data = json.loads(self.rfile.read(size))
            decide(data)
            self.send_response(200); self.end_headers(); self.wfile.write(b'{"accepted":true}')
        except Exception:
            self.send_error(409, 'Decision is stale or unavailable; refresh the dashboard')

    def do_GET(self):
        route = urlparse(self.path)
        try:
            if route.path == '/':
                body, kind = (HERE / 'dashboard.html').read_bytes(), 'text/html; charset=utf-8'
            elif route.path == '/status.json':
                status = json.loads((OUTPUT / 'status.json').read_text())
                status['job_name'] = json.loads((OUTPUT / 'launch.json').read_text())['name']
                body, kind = json.dumps(status).encode(), 'application/json'
            elif route.path == '/artifact':
                name = parse_qs(route.query).get('path', [''])[0]
                status = json.loads((OUTPUT / 'status.json').read_text())
                samples = ((status.get('worker') or {}).get('samples', [])
                           + (status.get('comparison') or {}).get('samples', []))
                if name not in {s['path'] for s in samples}:
                    self.send_error(404); return
                plan = json.loads((OUTPUT / 'launch.json').read_text())
                body = client().bucket(BUCKET).blob(plan['prefix'] + '/' + name).download_as_bytes(timeout=60)
                kind = 'audio/wav'
            else:
                self.send_error(404); return
            self.send_response(200); self.send_header('Content-Type', kind)
            self.send_header('Content-Length', str(len(body))); self.send_header('Cache-Control', 'no-store')
            self.end_headers(); self.wfile.write(body)
        except Exception:
            self.send_error(503)

    def log_message(self, *args):
        pass


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['prepare', 'launch', 'serve'])
    args = parser.parse_args()
    if args.action == 'prepare': prepare()
    elif args.action == 'launch': launch()
    else:
        threading.Thread(target=monitor, daemon=True).start()
        ThreadingHTTPServer(('127.0.0.1', 5186), Dashboard).serve_forever()


if __name__ == '__main__':
    main()
