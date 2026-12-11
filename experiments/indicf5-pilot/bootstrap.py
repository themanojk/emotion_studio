"""Standard-library startup entry point; credentials are injected separately by RunPod."""
import hashlib
import io
import json
import os
import pathlib
import subprocess
import sys
import tarfile
import threading
import urllib.request
from datetime import datetime, timezone

# The base image enables hf_transfer without guaranteeing the optional package.
# Set this before any Hub import, including in the child worker.
os.environ['HF_HUB_ENABLE_HF_TRANSFER'] = '0'

state = {'status': 'running', 'step': 'Downloading verified training worker'}
stop = threading.Event()


def heartbeat():
    while not stop.is_set():
        try:
            body = json.dumps({**state, 'updated_at': datetime.now(timezone.utc).isoformat()}).encode()
            request = urllib.request.Request(os.environ['PILOT_BOOTSTRAP_PROGRESS_URL'], data=body,
                method='PUT', headers={'Content-Type': 'application/json'})
            with urllib.request.urlopen(request, timeout=10):
                pass
        except Exception:
            print('Bootstrap heartbeat unavailable', flush=True)
        stop.wait(5)


def main():
    os.umask(0o077)
    thread = threading.Thread(target=heartbeat, daemon=True)
    thread.start()
    try:
        with urllib.request.urlopen(os.environ['PILOT_BUNDLE_URL'], timeout=120) as response:
            data = response.read(20 * 1024 * 1024 + 1)
        if hashlib.sha256(data).hexdigest() != os.environ['PILOT_BUNDLE_SHA256']:
            raise ValueError('Bundle checksum mismatch')
        root = pathlib.Path('/app')
        root.mkdir(exist_ok=True)
        with tarfile.open(fileobj=io.BytesIO(data), mode='r:gz') as archive:
            archive.extractall(root, filter='data')
        state['step'] = 'Installing training dependencies'
        subprocess.run([sys.executable, '-m', 'pip', 'install', '--no-cache-dir',
                        '-r', str(root / 'requirements.txt')], check=True,
                       timeout=int(os.environ['PILOT_PROGRESS_TIMEOUT_SECONDS']) if os.environ.get('PILOT_PROGRESS_TIMEOUT_SECONDS') else None)
        state.update(status='completed', step='Dependencies ready')
    except Exception as exc:
        state.update(status='failed', error_type=type(exc).__name__)
        print('Bootstrap failed: ' + type(exc).__name__, flush=True)
        stop.wait(6)
        raise SystemExit(1) from None
    finally:
        stop.set()
        thread.join(timeout=12)
    os.chdir(root)
    idle_timeout = os.environ.get('PILOT_PROGRESS_TIMEOUT_SECONDS')
    if idle_timeout:
        sys.path.insert(0, str(root))
        from worker_watchdog import wait_for_worker
        process = subprocess.Popen([sys.executable, str(root / 'cloud_runtime.py')])
        try:
            code = wait_for_worker(process, pathlib.Path('/workspace/pilot-job/progress-activity.json'), int(idle_timeout))
        except TimeoutError:
            print('Worker stopped after prolonged absence of measurable progress', flush=True)
            code = 1
        raise SystemExit(code)
    os.execv(sys.executable, [sys.executable, str(root / 'cloud_runtime.py')])


if __name__ == '__main__':
    main()
