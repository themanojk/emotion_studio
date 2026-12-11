"""Private GCS inputs, throttled heartbeat and immediate checkpoint uploads for a disposable GPU."""
import json
import os
import subprocess
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

from google.cloud import storage
from google.api_core.exceptions import NotFound


def utc_now():
    return datetime.now(timezone.utc).isoformat()


class CloudRun:
    def __init__(self, root, spec):
        self.root, self.spec = root, spec
        if not spec['output_prefix'].startswith('GPU_POC/training/indicf5-pilot/'):
            raise ValueError('Output must stay in the pilot training folder')
        if '..' in spec['output_prefix'].split('/'):
            raise ValueError('Unsafe output folder')
        self.client = storage.Client()
        self.bucket = self.client.bucket(spec['bucket'])
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.started = time.time()
        self.state = {'status': 'running', 'step': 'Preparing worker', 'started_at': utc_now(),
                      'step_started_at': utc_now(), 'history': [], 'samples': [],
                      'training_clips': len(spec['manifest']['samples'])}

    def progress(self, step, **details):
        with self.lock:
            if step != self.state['step']:
                self.state['history'].append({'step': self.state['step'],
                    'started_at': self.state['step_started_at'], 'ended_at': utc_now()})
                self.state.update(step=step, step_started_at=utc_now())
                for key in ('completed', 'total', 'loss', 'delivery', 'speaker_id'):
                    self.state.pop(key, None)
            self.state.update(details)
            if self.spec.get('training', {}).get('mode') in {'finite_training', 'checkpoint_evaluation'}:
                marker = self.root / 'progress-activity.json'
                temporary = marker.with_suffix('.tmp')
                temporary.write_text(json.dumps({'step': step, 'updated_at': utc_now()}))
                temporary.replace(marker)

    def put_status(self):
        with self.lock:
            value = {**self.state, 'updated_at': utc_now(), 'elapsed_seconds': time.time() - self.started}
        try:
            query = subprocess.run(['nvidia-smi', '--query-gpu=utilization.gpu,memory.used,memory.total',
                '--format=csv,noheader,nounits'], capture_output=True, text=True, timeout=3, check=True)
            use, memory, total = [float(x.strip()) for x in query.stdout.splitlines()[0].split(',')]
            value['gpu_metrics'] = {'utilization_percent': use, 'memory_used_mib': memory, 'memory_total_mib': total}
        except (OSError, ValueError, IndexError, subprocess.SubprocessError):
            value['gpu_metrics'] = None
        self.bucket.blob(self.spec['output_prefix'] + '/progress.json').upload_from_string(
            json.dumps(value, allow_nan=False), content_type='application/json', timeout=20)

    def heartbeat(self):
        while not self.stop.is_set():
            try:
                self.put_status()
            except Exception:
                print('Progress heartbeat unavailable; worker continues with local checkpoints', flush=True)
            self.stop.wait(5)

    def publish(self, path):
        from runner import digest
        name = str(path.relative_to(self.root))
        blob = self.bucket.blob(self.spec['output_prefix'] + '/' + name)
        checksum = digest(path)
        generation = 0
        try:
            blob.reload(timeout=30)
            generation = int(blob.generation)
            if (blob.metadata or {}).get('sha256') == checksum and blob.size == path.stat().st_size:
                return
            if name != 'result.json':
                raise ValueError('Refusing to replace an existing artifact with different content')
        except NotFound:
            pass
        blob.metadata = {'sha256': checksum}
        blob.cache_control = 'private, no-store'
        blob.upload_from_filename(str(path), if_generation_match=generation, timeout=120, checksum='auto')
        blob.reload(timeout=30)
        if blob.size != path.stat().st_size or (blob.metadata or {}).get('sha256') != checksum:
            raise ValueError('Uploaded artifact verification failed')
        if name.startswith('samples/') and path.suffix == '.json':
            sample = json.loads(path.read_text())
            with self.lock:
                self.state['samples'] = [s for s in self.state['samples'] if s['path'] != sample['path']] + [sample]

    def prepare_data(self):
        if self.spec.get('input_archives'):
            from training_io import prepare_archives
            return prepare_archives(self)
        from runner import digest, write_json
        directory = self.root / 'data'
        directory.mkdir(parents=True, exist_ok=True)
        rows = self.spec['manifest']['samples']
        def fetch(row):
            source = row['gcs_object']
            if not source.startswith(self.spec['input_prefix'] + '/') or '..' in source.split('/'):
                raise ValueError('Input lies outside the approved package')
            path = directory / row['audio']
            if path.parent != directory:
                raise ValueError('Unsafe input filename')
            blob = self.bucket.blob(source, generation=int(row['generation']))
            blob.download_to_filename(str(path), if_generation_match=int(row['generation']), timeout=120,
                                      checksum='auto')
            if digest(path) != row['sha256']:
                raise ValueError('Input checksum mismatch')
            return path
        self.progress('Downloading training clips', completed=0, total=len(rows))
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(fetch, row) for row in rows]
            for completed, future in enumerate(as_completed(futures), 1):
                future.result()
                self.progress('Downloading training clips', completed=completed, total=len(rows))
        write_json(directory / 'manifest.json', self.spec['manifest'])
        write_json(self.root / 'sample-prompts.json', self.spec['sample_texts'])

    def execute(self):
        thread = threading.Thread(target=self.heartbeat, daemon=True)
        thread.start()
        try:
            from runner import run
            from install_models import install
            self.progress('Downloading and verifying IndicF5 model')
            install(self.progress)
            if self.spec.get('training', {}).get('mode') == 'checkpoint_evaluation':
                from checkpoint_evaluation import run
                outcome = run(self)
            elif self.spec.get('training', {}).get('mode') == 'finite_training':
                from batch_training import run
                outcome = run(self)
            elif self.spec.get('training', {}).get('mode') == 'denoised_comparison':
                from denoised_training import run
                outcome = run(self)
            elif self.spec.get('training', {}).get('mode') == 'iterative':
                from iterative import run_iterative
                outcome = run_iterative(self.root, self.spec, self.progress, self.publish, self.prepare_data,
                                        self.review_checkpoint)
            else:
                run(self.root, self.progress, self.publish, prepare_data=self.prepare_data)
                outcome = 'completed'
            self.progress('Stopped with checkpoints saved' if outcome == 'stopped' else 'Completed')
            with self.lock:
                self.state['status'] = outcome
        except Exception as exc:
            with self.lock:
                self.state['status'] = 'failed'
                self.state['error_type'] = type(exc).__name__
                self.state['failed_step'] = self.state['step']
                # Retain source locations without exception messages, URLs or locals,
                # which can contain credentials from HTTP clients.
                self.state['error_frames'] = [
                    {'file': Path(frame.filename).name, 'function': frame.name, 'line': frame.lineno}
                    for frame in traceback.extract_tb(exc.__traceback__)[-8:]]
                self.state['error_reason'] = (
                    'optional_download_accelerator_missing'
                    if 'hf_transfer' in str(exc) and 'not available' in str(exc)
                    else 'checksum_mismatch' if 'checksum mismatch' in str(exc).lower()
                    else 'inspect_error_frames')
            raise
        finally:
            self.stop.set()
            thread.join(timeout=25)
            self.put_status()

    def review_checkpoint(self, key, epoch, update, count):
        self.progress('Awaiting your sample review', review_key=key, epoch=epoch,
                      optimizer_updates=update, checkpoint_count=count, awaiting_review=True)
        self.put_status()
        while True:
            try:
                decision = json.loads(self.bucket.blob(self.spec['output_prefix'] + '/control/' + key + '.json')
                                      .download_as_bytes(timeout=20))
            except NotFound:
                time.sleep(3)
                continue
            if decision.get('review_key') != key or decision.get('action') not in {'continue', 'stop'}:
                raise ValueError('Invalid checkpoint review decision')
            with self.lock:
                self.state.update(awaiting_review=False, review_key=None)
            return decision['action']


def main():
    os.umask(0o077)
    root = Path('/workspace/pilot-job')
    root.mkdir(parents=True, exist_ok=True)
    credential = root / 'adc.json'
    credential.write_text(os.environ.pop('PILOT_ADC_JSON'))
    os.environ['GOOGLE_APPLICATION_CREDENTIALS'] = str(credential)
    os.environ['INDICF5_MODEL_DIR'] = '/workspace/indicf5-model'
    spec = json.loads(Path('/app/job-spec.json').read_text())
    try:
        CloudRun(root, spec).execute()
    except Exception as exc:
        print('Pilot failed: ' + type(exc).__name__, flush=True)
        raise SystemExit(1) from None
    finally:
        credential.unlink(missing_ok=True)


if __name__ == '__main__':
    main()
