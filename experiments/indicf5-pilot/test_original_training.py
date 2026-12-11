"""Verify adaptation and safe checkpoint recovery without downloading model weights."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

import torch
from torch import nn

from trainer import install_adapters, restore, save, train_step


class SmallFlowModel(nn.Module):
    def __init__(self):
        super().__init__()
        self.transformer = nn.Module()
        self.transformer.transformer_blocks = nn.ModuleList(nn.Module() for _ in range(22))
        for block in self.transformer.transformer_blocks:
            block.attn = nn.Module()
            block.attn.to_q = nn.Linear(4, 4)
            block.attn.to_v = nn.Linear(4, 4)

    def forward(self, values, text):
        for block in self.transformer.transformer_blocks:
            values = values + (block.attn.to_q(values) + block.attn.to_v(values)) / 22
        return values.square().mean(), None, None


class HindiTrainingTest(unittest.TestCase):
    def setUp(self):
        self.workspace = TemporaryDirectory()
        self.addCleanup(self.workspace.cleanup)
        self.checkpoint = Path(self.workspace.name) / 'adapter.safetensors'
        self.metadata = {'format': 'synthetic', 'fixture': 'original'}
        torch.manual_seed(527)
        self.cfm = SmallFlowModel()
        self.base = {name: value.detach().clone() for name, value in self.cfm.state_dict().items()}
        self.waveform = torch.ones((1, 4))
        self.adapters = install_adapters(self.cfm)

    def test_frozen_base_and_complete_adapter_checkpoint_can_resume(self):
        train_step(self.cfm, self.adapters, self.waveform, [])
        save(self.checkpoint, self.adapters, self.metadata, steps=1)
        for block_id, block in enumerate(self.cfm.transformer.transformer_blocks):
            for name in ('to_q', 'to_v'):
                projection = getattr(block.attn, name)
                base = getattr(projection, 'base', projection)
                prefix = f'transformer.transformer_blocks.{block_id}.attn.{name}'
                for key, value in base.named_parameters():
                    self.assertTrue(torch.equal(self.base[f'{prefix}.{key}'], value))
                    self.assertFalse(value.requires_grad)

        resumed = SmallFlowModel()
        resumed.load_state_dict(self.base)
        adapters = install_adapters(resumed)
        self.assertEqual(restore(self.checkpoint, adapters, self.metadata), 1)
        self.assertTrue(all(torch.equal(value, adapters[name]) for name, value in self.adapters.items()))
        train_step(resumed, adapters, self.waveform, [])
        self.assertTrue(any(not torch.equal(value, adapters[name]) for name, value in self.adapters.items()))

    def test_checkpoint_rejects_another_fixture_and_preserves_original(self):
        save(self.checkpoint, self.adapters, self.metadata, steps=2)
        with self.assertRaises(ValueError):
            restore(self.checkpoint, self.adapters, {**self.metadata, 'fixture': 'changed'})
        with self.assertRaises(FileExistsError):
            save(self.checkpoint, self.adapters, self.metadata, steps=3)
        self.assertEqual(restore(self.checkpoint, self.adapters, self.metadata), 2)

    def test_unknown_model_does_not_receive_adapters(self):
        wrong = SimpleNamespace(transformer=SimpleNamespace(transformer_blocks=[]))
        with self.assertRaises(ValueError):
            install_adapters(wrong)

    def test_previous_clip_gradients_do_not_change_the_next_update(self):
        import copy

        clean = copy.deepcopy(self.cfm)
        clean_adapters = {
            name: value for name, value in clean.named_parameters() if value.requires_grad
        }
        for value in self.adapters.values():
            value.grad = torch.full_like(value, 100.0)
        train_step(self.cfm, self.adapters, self.waveform, [])
        train_step(clean, clean_adapters, self.waveform, [])
        for expected, actual in zip(clean.parameters(), self.cfm.parameters()):
            self.assertTrue(torch.equal(expected, actual))
