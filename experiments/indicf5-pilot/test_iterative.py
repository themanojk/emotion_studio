import unittest
import json
import hashlib
from types import SimpleNamespace
from unittest.mock import patch, Mock
from pathlib import Path
from tempfile import TemporaryDirectory

import torch

from iterative import epoch_batches, checkpoint_positions, learning_rate, save_state, restore_state, run_iterative
from trainer import install_adapters, train_step, save
from test_original_training import SmallFlowModel


class IterativeTests(unittest.TestCase):
    def test_training_stops_at_first_review_without_another_update(self):
        rows = [{'audio':f'clip-{i:06d}.wav','speaker_id':'src5-voice1','split':'train',
                 'sha256':hashlib.sha256(str(i).encode()).hexdigest(),'text':'synthetic',
                 'duration_ms':6000} for i in range(1134)]
        spec = {'manifest':{'samples':rows},'sample_texts':['a','b','c'],
                'training':{'batch_size':4,'checkpoint_every':96,'learning_rate':1e-4,
                            'warmup_updates':30,'weight_decay':0.01}}
        review = Mock(return_value='stop')
        with TemporaryDirectory() as directory:
            root = Path(directory)
            def prepare():
                (root/'data').mkdir()
                (root/'data'/'manifest.json').write_text(json.dumps(spec['manifest']))
            with patch('iterative.torch.cuda.is_available',return_value=True), \
                 patch('iterative.torch.cuda.is_bf16_supported',return_value=True), \
                 patch('iterative.gpu_model',return_value=SimpleNamespace(cfm=SmallFlowModel())), \
                 patch('iterative.batch_pair',return_value=(torch.ones(1,4),[],None)), \
                 patch('iterative.generate_samples',return_value=[]):
                self.assertEqual(run_iterative(root,spec,Mock(),Mock(),prepare,review),'stopped')
            review.assert_called_once_with('update-000096',1,96,1)
            result = json.loads((root/'result.json').read_text())
            self.assertEqual(result['updates'],96)
            self.assertEqual(len(result['checkpoints']),1)
            self.assertEqual(len(list((root/'checkpoints').rglob('*.safetensors'))),1)

    def test_cleaned_run_finishes_one_pass_without_review_wait(self):
        rows = [{'audio':f'clip-{i:06d}.wav','speaker_id':'src5-voice1','split':'train',
                 'sha256':hashlib.sha256(str(i).encode()).hexdigest(),'text':'synthetic',
                 'duration_ms':6000} for i in range(1134)]
        reference = {**rows[696], 'audio':'reference-initial.wav'}
        spec = {'manifest':{'samples':rows},'sample_texts':['a','b','c'],
                'initialization_reference':reference,
                'training':{'mode':'denoised_comparison','passes':1,'review_each_checkpoint':False,
                            'batch_size':4,'checkpoint_every':96,'learning_rate':1e-4,
                            'warmup_updates':30,'weight_decay':0.01}}
        review, finish = Mock(), Mock(return_value=[])
        with TemporaryDirectory() as directory:
            root=Path(directory)
            def prepare():
                (root/'data').mkdir()
                (root/'data'/'manifest.json').write_text(json.dumps(spec['manifest']))
            with patch('iterative.torch.cuda.is_available',return_value=True), \
                 patch('iterative.torch.cuda.is_bf16_supported',return_value=True), \
                 patch('iterative.gpu_model',return_value=SimpleNamespace(cfm=SmallFlowModel())), \
                 patch('iterative.batch_pair',return_value=(torch.ones(1,4),[],None)) as batch, \
                 patch('iterative.generate_samples',return_value=[]) as generate:
                self.assertEqual(run_iterative(root,spec,Mock(),Mock(),prepare,review,finish),'completed')
            self.assertEqual(batch.call_count,284)
            review.assert_not_called(); finish.assert_called_once()
            generate.assert_called_once()
            self.assertEqual(generate.call_args.args[4][0]['audio'],'reference-initial.wav')
            result=json.loads((root/'result.json').read_text())
            self.assertEqual([r['update'] for r in result['checkpoints']],[96,192,284])
            self.assertEqual(result['updates'],284)
            self.assertEqual(result['status'],'completed')
            self.assertEqual(len(list((root/'checkpoints').rglob('*.state.pt'))),3)

    def test_every_clip_once_per_pass_and_order_changes(self):
        rows = [{'audio': str(i), 'duration_ms': 2000 + i} for i in range(1134)]
        first, second = epoch_batches(rows, 1), epoch_batches(rows, 2)
        for batches in (first, second):
            self.assertEqual(len(batches), 284)
            self.assertEqual(sorted(r['audio'] for batch in batches for r in batch), sorted(r['audio'] for r in rows))
            self.assertTrue(all(1 <= len(batch) <= 4 for batch in batches))
        self.assertNotEqual(first, second)
        self.assertEqual(first, epoch_batches(rows, 1))

    def test_three_review_checkpoints_per_pass(self):
        self.assertEqual(checkpoint_positions(284, 96), [96, 192, 284])

    def test_schedule_warms_up_then_decays_without_zero_updates(self):
        c = {'learning_rate': 1e-4, 'warmup_updates': 30}
        values = [learning_rate(i, c) for i in [1, 30, 31, 96, 852]]
        self.assertTrue(all(0 < x <= 1e-4 for x in values))
        self.assertLess(values[0], values[1])
        self.assertGreater(values[2], values[-1])

    def test_adamw_state_resume_matches_uninterrupted_next_update(self):
        torch.manual_seed(4)
        model = SmallFlowModel()
        parameters = install_adapters(model)
        optimizer = torch.optim.AdamW(parameters.values(), lr=1e-4)
        waveform = torch.ones(1, 4)
        metadata = {'format': 'synthetic-iterative'}
        train_step(model, parameters, waveform, [], optimizer=optimizer)
        with TemporaryDirectory() as directory:
            checkpoint = Path(directory) / 'step.safetensors'
            state = Path(directory) / 'step.state.pt'
            save(checkpoint, parameters, metadata, 1)
            save_state(state, optimizer, metadata, 1, 1, 1, [], checkpoint)
            torch.manual_seed(4)
            resumed = SmallFlowModel()
            other_parameters = install_adapters(resumed)
            other_optimizer = torch.optim.AdamW(other_parameters.values(), lr=1e-4)
            value = restore_state(state, checkpoint, other_parameters, other_optimizer, metadata)
            self.assertEqual(value['update'], 1)
            self.assertTrue(other_optimizer.state)
            train_step(model, parameters, waveform, [], optimizer=optimizer)
            train_step(resumed, other_parameters, waveform, [], optimizer=other_optimizer)
            for k in parameters:
                self.assertTrue(torch.equal(parameters[k], other_parameters[k]))
            with self.assertRaises(ValueError):
                restore_state(state, checkpoint, other_parameters, other_optimizer, {'format': 'wrong'})


if __name__ == '__main__':
    unittest.main()
