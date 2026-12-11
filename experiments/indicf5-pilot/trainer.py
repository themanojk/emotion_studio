"""Offline IndicF5 adaptation check on a synthetic or consented Hindi pair."""
import argparse
import hashlib
import json
import random
import tempfile
from pathlib import Path

import torch
from safetensors import safe_open
from safetensors.torch import save_file
from torch import nn

from contracts import REVISION

RANK = 8
ADAPTER_FORMAT = 'indicf5-hindi-attention-v1'
BASE_SEED = 7934


class LowRankProjection(nn.Module):
    """Attach a small, initially zero update to a frozen attention projection."""

    def __init__(self, base):
        super().__init__()
        self.base = base
        options = dict(device=base.weight.device, dtype=base.weight.dtype)
        self.down = nn.Linear(base.in_features, RANK, bias=False, **options)
        self.up = nn.Linear(RANK, base.out_features, bias=False, **options)
        nn.init.zeros_(self.up.weight)

    def forward(self, values):
        return self.base(values) + self.up(self.down(values))


def install_adapters(cfm):
    """Adapt query and value projections in the last four DiT blocks."""
    blocks = cfm.transformer.transformer_blocks
    if len(blocks) != 22:
        raise ValueError('Unexpected IndicF5 architecture')
    projections = {
        f'{index}.{name}': (blocks[index].attn, name)
        for index in range(18, 22) for name in ('to_q', 'to_v')
    }
    if any(not isinstance(getattr(attn, name), nn.Linear) for attn, name in projections.values()):
        raise ValueError('Unexpected attention projection')
    cfm.requires_grad_(False)
    parameters = {}
    for key, (attention, name) in projections.items():
        adapter = LowRankProjection(getattr(attention, name))
        setattr(attention, name, adapter)
        parameters[f'{key}.down'] = adapter.down.weight
        parameters[f'{key}.up'] = adapter.up.weight
    return parameters


def train_step(cfm, parameters, waveform, tokens, lens=None, optimizer=None):
    """Use the caller's persistent optimizer; retain SGD for the original pilot."""
    if optimizer is None:
        optimizer = torch.optim.SGD(parameters.values(), lr=1e-4)
    optimizer.zero_grad(set_to_none=True)
    before = {name: value.detach().clone() for name, value in parameters.items()}
    cfm.train()
    arguments = {'lens': lens} if lens is not None else {}
    with torch.autocast(device_type='cuda', dtype=torch.bfloat16, enabled=waveform.is_cuda):
        loss, _, _ = cfm(waveform, text=tokens, **arguments)
    if not bool(torch.isfinite(loss)):
        raise ValueError('Nonfinite training loss')
    loss.backward()
    torch.nn.utils.clip_grad_norm_(parameters.values(), max_norm=1.0, error_if_nonfinite=True)
    optimizer.step()
    if not all(bool(torch.isfinite(value).all()) for value in parameters.values()):
        raise ValueError('Nonfinite adapter weights')
    if all(torch.equal(before[name], value) for name, value in parameters.items()):
        raise ValueError('Flow-matching step did not update adapter weights')
    return float(loss.detach())


def restore(checkpoint, parameters, metadata):
    """Restore only tensors matching the pinned model and exact fixture pair."""
    with safe_open(checkpoint, framework='pt') as snapshot:
        saved = snapshot.metadata() or {}
        steps = int(saved.get('steps', '0'))
        if (steps < 1 or any(saved.get(key) != value for key, value in metadata.items())
                or set(snapshot.keys()) != set(parameters)):
            raise ValueError('Incompatible IndicF5 adapter checkpoint')
        tensors = {name: snapshot.get_tensor(name) for name in parameters}
    for name, tensor in tensors.items():
        value = parameters[name]
        if tensor.shape != value.shape or tensor.dtype != value.dtype or not torch.isfinite(tensor).all():
            raise ValueError('Invalid IndicF5 adapter tensor')
    with torch.no_grad():
        for name, value in parameters.items():
            value.copy_(tensors[name])
    return steps


def save(checkpoint, parameters, metadata, steps):
    """Publish a complete checkpoint without overwriting any existing result."""
    with tempfile.TemporaryDirectory(dir=checkpoint.parent) as private_dir:
        temp_path = Path(private_dir) / 'adapter.safetensors'
        save_file({name: value.detach().cpu() for name, value in parameters.items()},
                  temp_path, metadata={**metadata, 'steps': str(steps)})
        temp_path.chmod(0o600)
        checkpoint.hardlink_to(temp_path)


def read_fixture(wav, transcript):
    import soundfile
    from f5_tts.model.utils import convert_char_to_pinyin

    with soundfile.SoundFile(wav) as source:
        if (source.format != 'WAV' or source.subtype != 'PCM_16' or source.channels != 1
                or source.samplerate != 24000 or not 12000 <= source.frames <= 240000):
            raise ValueError('Expected a 0.5–10 second mono PCM16 WAV at 24 kHz')
        waveform = torch.from_numpy(source.read(dtype='float32')).unsqueeze(0)
    with transcript.open('rb') as source:
        text = source.read(4097).decode('utf-8').strip()
    if not 0 < len(text) <= 500 or not any('\u0900' <= char <= '\u097f' for char in text):
        raise ValueError('Expected a short Hindi transcript in Devanagari')
    if waveform.square().mean().sqrt() < 0.003:
        raise ValueError('Fixture audio is silent')
    metadata = {
        'format': ADAPTER_FORMAT, 'base_revision': REVISION,
        'audio_sha256': hashlib.sha256(waveform.numpy().tobytes()).hexdigest(),
        'text_sha256': hashlib.sha256(text.encode()).hexdigest(),
    }
    return waveform, convert_char_to_pinyin([text]), metadata


def run(args):
    from model_loader import load_model

    if args.device == 'cuda' and not torch.cuda.is_available():
        raise ValueError('CUDA is unavailable')
    waveform, tokens, metadata = read_fixture(args.wav, args.transcript)
    torch.manual_seed(BASE_SEED)
    cfm = load_model().cfm.to(args.device)
    parameters = install_adapters(cfm)
    step = restore(args.resume, parameters, metadata) if args.resume else 0
    torch.manual_seed(BASE_SEED + step)
    random.seed(BASE_SEED + step)
    loss = train_step(cfm, parameters, waveform.to(args.device), tokens)
    save(args.output, parameters, metadata, step + 1)
    print(json.dumps({'steps': step + 1, 'loss': loss, 'device': args.device}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--wav', type=Path, required=True)
    parser.add_argument('--transcript', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--resume', type=Path)
    parser.add_argument('--device', choices=('cpu', 'cuda'), default='cuda')
    args = parser.parse_args()
    try:
        run(args)
    except (OSError, RuntimeError, ValueError):
        raise SystemExit('Hindi training check failed. Check model files, device, and fixture.') from None


if __name__ == '__main__':
    main()
