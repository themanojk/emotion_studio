"""Provision only pinned checkpoint data on the evaluation host, never on API requests."""
import hashlib
import os
import shutil
from pathlib import Path

from contracts import MODEL, REVISION
from model_loader import VOCAB_SHA256, WEIGHTS_SHA256, VOCODER_REVISION, VOCODER_CONFIG_SHA256


def checksum(path):
    digest = hashlib.sha256()
    with path.open('rb') as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def install(progress=None):
    from huggingface_hub import hf_hub_download
    root = Path(os.environ.get('INDICF5_MODEL_DIR', '/models/indicf5'))
    root.mkdir(parents=True, exist_ok=True)
    for filename, target, digest in [
        ('model.safetensors', 'model.safetensors', WEIGHTS_SHA256),
        ('checkpoints/vocab.txt', 'vocab.txt', VOCAB_SHA256),
    ]:
        if progress:
            progress('Downloading IndicF5 artifact', artifact=filename)
        destination = root / target
        if destination.exists() and checksum(destination) == digest:
            continue
        source = Path(hf_hub_download(MODEL, filename, revision=REVISION))
        if progress:
            progress('Verifying IndicF5 artifact', artifact=filename)
        if checksum(source) != digest:
            raise ValueError('Pinned IndicF5 artifact checksum mismatch')
        shutil.copyfile(source, destination)
    if progress:
        progress('Downloading vocoder configuration', artifact='config.yaml')
    vocoder = hf_hub_download('charactr/vocos-mel-24khz', 'config.yaml', revision=VOCODER_REVISION)
    if checksum(Path(vocoder)) != VOCODER_CONFIG_SHA256:
        raise ValueError('Pinned vocoder configuration checksum mismatch')
    shutil.copyfile(vocoder, root / 'vocos.yaml')
    (root / 'revision').write_text(REVISION)
    print('Pinned IndicF5 checkpoint data installed', flush=True)


if __name__ == '__main__':
    try:
        install()
    except Exception:
        raise SystemExit('IndicF5 model installation failed') from None
