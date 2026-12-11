"""Pilot grouping and holdout rules; no model execution or network access."""

import hashlib
import json
from pathlib import PurePosixPath

SAMPLE_MIN_SECONDS = 10.0
SAMPLE_TARGET_SECONDS = 15.0
SAMPLE_MAX_SECONDS = 30.0


def group_samples(rows, train_all=False):
    """Adapt each speaker independently, retaining delivery labels as metadata."""
    groups = {}
    audio_paths, digests = set(), set()
    for original in rows:
        row = dict(original)
        speaker = row.get('speaker_id')
        path = PurePosixPath(row.get('audio', ''))
        if not isinstance(speaker, str) or not speaker.strip():
            raise ValueError('A speaker identity is required for every clip')
        if (path.is_absolute() or len(path.parts) != 1 or path.suffix != '.wav'
                or '\\' in str(path) or str(path) in audio_paths):
            raise ValueError('Unsafe or repeated audio path')
        digest = row.get('sha256', '')
        if (len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest)
                or digest in digests):
            raise ValueError('Invalid or duplicate audio checksum')
        if row.get('split') not in {'train', 'validation'}:
            raise ValueError('Each clip must belong to an explicit split')
        if not isinstance(row.get('text'), str) or not row['text'].strip():
            raise ValueError('Empty transcript')
        if not 500 <= row.get('duration_ms', 0) <= 15000:
            raise ValueError('Unsupported clip duration')
        audio_paths.add(str(path))
        digests.add(digest)
        key = 'speaker-' + hashlib.sha256(speaker.encode()).hexdigest()[:24]
        row['adaptation_id'] = key
        groups.setdefault(key, []).append(row)
    if not groups:
        raise ValueError('Dataset is empty')
    for group in groups.values():
        if not train_all and {r['split'] for r in group} != {'train', 'validation'}:
            raise ValueError('Every speaker needs separate training and validation clips')
    return groups


def validate_sample_duration(seconds):
    """Never pad short generated samples to claim the requested duration."""
    if not SAMPLE_MIN_SECONDS <= seconds <= SAMPLE_MAX_SECONDS:
        raise ValueError('Generated sample must be between ten and thirty seconds')


def sample_binding(reference, text, checkpoint_sha256):
    """Bind cached samples to their exact reference, prompt and trained adapter."""
    return hashlib.sha256(json.dumps({
        'reference': reference['sha256'], 'text': text,
        'checkpoint': checkpoint_sha256, 'target_seconds': SAMPLE_TARGET_SECONDS,
    }, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
