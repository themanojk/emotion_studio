"""Strict eager loader for the audited IndicF5 release; no Hub remote Python code."""
import hashlib
import os
from pathlib import Path

from contracts import REVISION

VOCAB_SHA256 = 'd3a5ff6aac12ea4fb50628a66a97b20c1e83b9e5ca356e5afae17b511cda96df'
WEIGHTS_SHA256 = 'ba7f3671180fb7784e24bd1dafc96e729a38ce02e7f6d3877cdef32525a1865c'
WEIGHTS_BYTES = 1402789408
VOCODER_CONFIG_SHA256 = 'da9033922f969a47f0c160010226919e59f27761fd5066f3828d46de6650b0fc'
VOCODER_REVISION = '0feb3fdd929bcd6649e0e7c5a688cf7dd012ef21'


def split_weights(state):
    groups = {'ema_model': {}, 'vocoder': {}}
    for name, value in state.items():
        group, separator, key = name.partition('._orig_mod.')
        if not separator or group not in groups or not key:
            raise ValueError('Unexpected IndicF5 tensor namespace')
        groups[group][key] = value
    if not all(groups.values()):
        raise ValueError('Incomplete IndicF5 checkpoint')
    return groups


def model_paths():
    root = Path(os.environ.get('INDICF5_MODEL_DIR', '/models/indicf5'))
    vocab, weights = root / 'vocab.txt', root / 'model.safetensors'
    if (root / 'revision').read_text().strip() != REVISION:
        raise ValueError('IndicF5 snapshot revision mismatch')
    if weights.stat().st_size != WEIGHTS_BYTES:
        raise ValueError('IndicF5 checkpoint is missing or incomplete')
    if hashlib.sha256(vocab.read_bytes()).hexdigest() != VOCAB_SHA256:
        raise ValueError('IndicF5 vocabulary changed')
    config = root / 'vocos.yaml'
    if hashlib.sha256(config.read_bytes()).hexdigest() != VOCODER_CONFIG_SHA256:
        raise ValueError('IndicF5 vocoder configuration changed')
    return vocab, weights, config


def load_model():
    import torch
    from f5_tts.model import CFM, DiT
    from f5_tts.model.utils import get_tokenizer
    from safetensors.torch import load_file
    from vocos import Vocos
    vocab, weights, config = model_paths()
    torch.set_num_threads(2)
    state = split_weights(load_file(str(weights), device='cpu'))
    vocabulary, size = get_tokenizer(str(vocab), 'custom')
    cfm = CFM(
        transformer=DiT(dim=1024, depth=22, heads=16, ff_mult=2, text_dim=512,
                        conv_layers=4, text_num_embeds=size, mel_dim=100),
        mel_spec_kwargs=dict(n_fft=1024, hop_length=256, win_length=1024,
                             n_mel_channels=100, target_sample_rate=24000, mel_spec_type='vocos'),
        odeint_kwargs=dict(method='euler'), vocab_char_map=vocabulary,
    )
    vocoder = Vocos.from_hparams(str(config))
    # Hub keys include torch.compile prefixes. Strip only those audited namespaces.
    # Strict assignment rejects a generic F5 checkpoint or vocabulary/model shape mismatch.
    cfm.load_state_dict(state['ema_model'], strict=True, assign=True)
    vocoder.load_state_dict(state['vocoder'], strict=True, assign=True)
    cfm.eval()
    vocoder.eval()
    return ReferenceModel(cfm, vocoder)


class ReferenceModel:
    def __init__(self, cfm, vocoder):
        self.cfm, self.vocoder = cfm, vocoder

    def __call__(self, text, ref_audio_path, ref_text, target_seconds=None):
        import soundfile as sf
        import torch
        from f5_tts.model.utils import convert_char_to_pinyin
        # The approved pair is decoded as PCM, without trimming, ASR or codec subprocesses.
        samples, rate = sf.read(ref_audio_path, dtype='float32', always_2d=True)
        if rate != 24000 or samples.shape[1] != 1:
            raise ValueError('Unexpected IndicF5 reference format')
        audio = torch.from_numpy(samples.T.copy()).to(self.cfm.device)
        rms = torch.sqrt(torch.mean(torch.square(audio)))
        if not torch.isfinite(rms) or rms <= 0:
            raise ValueError('Silent reference')
        if rms < 0.1:
            audio = audio * 0.1 / rms
        # Preserve upstream duration/tokenization and use its supported 16-step CPU sampler.
        reference = ref_text + ' '
        frames = audio.shape[-1] // 256
        generated_frames = (
            int(target_seconds * 24000 / 256)
            if target_seconds is not None
            else int(frames / len(reference.encode('utf-8')) * len(text.encode('utf-8')))
        )
        if not 1 <= generated_frames <= 24000 * 30 // 256:
            raise ValueError('Estimated output exceeds the evaluation duration limit')
        with torch.inference_mode():
            generated, _ = self.cfm.sample(
                cond=audio, text=convert_char_to_pinyin([reference + text]),
                duration=frames + generated_frames, steps=16,
                cfg_strength=2.0, sway_sampling_coef=-1,
            )
            mel = generated[:, frames:, :].to(torch.float32).permute(0, 2, 1)
            output = self.vocoder.decode(mel)
            if rms < 0.1:
                output = output * rms / 0.1
            return output.squeeze().cpu().numpy()
