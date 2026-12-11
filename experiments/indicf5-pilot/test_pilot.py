"""Synthetic regression coverage; no weights, real audio or paid compute."""
import copy
import hashlib
import unittest
from tempfile import TemporaryDirectory
from pathlib import Path

import numpy as np
from unittest.mock import patch

from delivery import resolve_delivery, style_examples, style_metadata
from pilot_data import group_samples, validate_sample_duration, sample_binding
from runner import latest_checkpoint, render, comparison_references


def row(speaker='one', split='train', name='first'):
    return {'speaker_id': speaker, 'split': split, 'audio': name + '.wav',
            'sha256': hashlib.sha256(name.encode()).hexdigest(), 'text': 'synthetic words',
            'duration_ms': 6000, 'delivery_labels': ['neutral']}


class PilotTests(unittest.TestCase):
    def test_two_speakers_do_not_share_an_adapter(self):
        rows = [row(), row('two', name='second')]
        groups = group_samples(rows, train_all=True)
        self.assertEqual(len(groups), 2)
        self.assertTrue(all(len({r['speaker_id'] for r in g}) == 1 for g in groups.values()))

    def test_all_clips_policy_includes_previously_held_out_rows(self):
        groups = group_samples([row(), row(split='validation', name='second')], train_all=True)
        self.assertEqual(sum(map(len, groups.values())), 2)

    def test_missing_split_or_speaker_is_rejected(self):
        for field in ['split', 'speaker_id']:
            item = row(); item.pop(field)
            with self.assertRaises(ValueError): group_samples([item], train_all=True)

    def test_duplicate_audio_cannot_enter_twice(self):
        a, b = row(), row(name='second')
        b['sha256'] = a['sha256']
        with self.assertRaises(ValueError): group_samples([a, b], train_all=True)

    def test_path_traversal_is_rejected(self):
        for name in ['../x.wav', '/x.wav', 'a\\x.wav']:
            item = row(); item['audio'] = name
            with self.assertRaises(ValueError): group_samples([item], train_all=True)

    def test_short_sample_is_not_accepted_or_padded(self):
        with self.assertRaises(ValueError): validate_sample_duration(9.99)
        validate_sample_duration(10)

    def test_sample_cache_changes_with_reference_prompt_or_checkpoint(self):
        original = sample_binding(row(), 'one', 'base')
        for reference, text, checkpoint in [(row(name='other'), 'one', 'base'),
                                             (row(), 'two', 'base'), (row(), 'one', 'trained')]:
            self.assertNotEqual(original, sample_binding(reference, text, checkpoint))

    def test_missing_smile_reference_is_explicit(self):
        selected = comparison_references([row()])
        self.assertTrue(selected[0]['matching_reference_available'])
        self.assertFalse(selected[1]['matching_reference_available'])

    def test_render_checks_actual_length(self):
        class Model:
            class CFM:
                def eval(self): pass
            cfm = CFM()
            def __call__(self, *args, **kwargs): return np.ones(9 * 24000, dtype=np.float32) * .1
        with TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaises(ValueError):
                render(Model(), root, row(), 'synthetic', root / 'sample.wav', 1)
            self.assertFalse((root / 'sample.wav').exists())

    def test_checkpoint_resume_selects_latest_and_rejects_out_of_range(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertEqual(latest_checkpoint(root, 'speaker', 100), (0, None))
            checkpoint = root / 'checkpoints/speaker/step-000025.safetensors'
            checkpoint.touch()
            self.assertEqual(latest_checkpoint(root, 'speaker', 100), (25, checkpoint))
            with self.assertRaises(ValueError): latest_checkpoint(root, 'speaker', 20)


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.row = row()
        self.row['delivery_spans'] = [{'label': 'speaker_smiling', 'start_seconds': 2.,
                                      'end_seconds': 3., 'reviewer': 'auto'}]
        self.row['words'] = [{'start_seconds': 1., 'end_seconds': 2.1, 'text': 'excluded'},
                             {'start_seconds': 2.1, 'end_seconds': 2.5, 'text': 'first'},
                             {'start_seconds': 2.5, 'end_seconds': 2.9, 'text': 'second'},
                             {'start_seconds': 2.9, 'end_seconds': 3.2, 'text': 'excluded'}]

    def test_only_complete_words_inside_labelled_span_are_used(self):
        self.row['words'] = self.row['words'][1:3]
        example, = style_examples([self.row], 'speaker_smiling')
        self.assertEqual(example['text'], 'first second')
        self.assertEqual((example['crop_start_seconds'], example['crop_end_seconds']), (2., 3.))
        self.assertEqual(example['label_quality'], 'not_independently_verified')

    def test_short_or_unaligned_span_is_unavailable(self):
        item = copy.deepcopy(self.row); item['words'] = []
        self.assertEqual(style_examples([item], 'speaker_smiling'), [])

    def test_full_annotation_retains_context_around_a_short_word(self):
        item = copy.deepcopy(self.row)
        item['words'] = [{'start_seconds': 2.3, 'end_seconds': 2.57, 'text': 'word'}]
        example, = style_examples([item], 'speaker_smiling')
        self.assertEqual(example['crop_end_seconds'] - example['crop_start_seconds'], 1.)

    def test_boundary_crossing_word_is_not_silently_truncated(self):
        self.assertEqual(style_examples([self.row], 'speaker_smiling'), [])

    def test_standalone_laughter_is_not_mislabelled_as_speech(self):
        with self.assertRaises(ValueError): style_examples([self.row], 'standalone_laughter')

    def test_style_cannot_silently_select_another_speaker(self):
        checkpoints = [{'speaker_id': 'one', 'delivery': 'speaker_smiling'}]
        with self.assertRaises(ValueError): resolve_delivery(checkpoints, 'two', 'speaker_smiling')
        with self.assertRaises(ValueError): resolve_delivery(checkpoints, 'one', 'happy')

    def test_style_checkpoint_is_bound_to_base_voice(self):
        examples = style_examples([self.row], 'speaker_smiling')
        self.assertNotEqual(style_metadata({}, 'base1', 'speaker_smiling', examples),
                            style_metadata({}, 'base2', 'speaker_smiling', examples))
