"""Model setup regressions without real weights, model execution or paid compute."""
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch, Mock


class ModelSetupTests(unittest.TestCase):
    def test_failed_gpu_model_load_prevents_clip_download(self):
        from runner import run
        download = Mock()
        with patch('runner.torch.cuda.is_available', return_value=True), \
             patch('runner.torch.cuda.is_bf16_supported', return_value=True), \
             patch('runner.gpu_model', side_effect=ValueError('model failure')):
            with self.assertRaisesRegex(ValueError, 'model failure'):
                run(Path('/unused'), Mock(), Mock(), prepare_data=download)
        download.assert_not_called()

    def test_model_load_precedes_clip_download(self):
        from runner import run
        events = []
        with TemporaryDirectory() as root, \
             patch('runner.torch.cuda.is_available', return_value=True), \
             patch('runner.torch.cuda.is_bf16_supported', return_value=True), \
             patch('runner.gpu_model', side_effect=lambda: events.append('model')):
            with self.assertRaises(FileNotFoundError):
                run(Path(root), Mock(), Mock(), prepare_data=lambda: events.append('clips'))
        self.assertEqual(events, ['model', 'clips'])

    def test_bootstrap_overrides_inherited_optional_accelerator_before_hub_import(self):
        script = """
import os, runpy
runpy.run_path('bootstrap.py', run_name='bootstrap_test')
from huggingface_hub import constants
assert os.environ['HF_HUB_ENABLE_HF_TRANSFER'] == '0'
assert constants.HF_HUB_ENABLE_HF_TRANSFER is False
"""
        result = subprocess.run(
            [sys.executable, '-c', script], cwd=Path(__file__).parent,
            env={**os.environ, 'HF_HUB_ENABLE_HF_TRANSFER': '1'},
            capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
