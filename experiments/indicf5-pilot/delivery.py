"""Convert delivery spans into speech-aligned examples, never whole-clip guesses."""
import hashlib
import json
import math

SPEECH_STYLES = ('speaker_smiling', 'speaker_laughing_words')


def style_examples(rows, label):
    """Retain the full tagged audio interval when its transcript is unambiguous."""
    if label not in SPEECH_STYLES:
        raise ValueError('Unsupported speech delivery label')
    examples = []
    seen = set()
    for row in rows:
        duration = row['duration_ms'] / 1000
        for span in row.get('delivery_spans', []):
            if span.get('label') != label:
                continue
            start, end = span['start_seconds'], span['end_seconds']
            if not (math.isfinite(start) and math.isfinite(end) and 0 <= start < end <= duration + .001):
                raise ValueError('Delivery span lies outside its audio')
            words = [word for word in row.get('words', [])
                     if start <= word['start_seconds'] < word['end_seconds'] <= end
                     and str(word.get('text', '')).strip()]
            words.sort(key=lambda word: word['start_seconds'])
            if not words:
                continue
            crossing = [word for word in row.get('words', [])
                        if word['start_seconds'] < end and word['end_seconds'] > start
                        and (word['start_seconds'] < start or word['end_seconds'] > end)]
            if end - start < .5 or crossing:
                continue
            first, last = start, end
            key = (row['audio'], first, last, label)
            if key in seen:
                continue
            seen.add(key)
            examples.append({**row, 'crop_start_seconds': first, 'crop_end_seconds': last,
                             'text': ' '.join(word['text'].strip() for word in words),
                             'delivery_label': label, 'label_reviewer': span.get('reviewer'),
                             'label_quality': 'not_independently_verified'})
    return examples


def style_metadata(base_metadata, base_digest, label, examples):
    """Bind a style adapter to its trained voice and exact aligned examples."""
    selection = [{'audio': row['sha256'], 'start': row['crop_start_seconds'],
                  'end': row['crop_end_seconds'], 'text': row['text']} for row in examples]
    return {**base_metadata, 'delivery_label': label, 'base_adapter_sha256': base_digest,
            'selection_sha256': hashlib.sha256(json.dumps(selection, sort_keys=True,
                                                         ensure_ascii=False).encode()).hexdigest()}


def resolve_delivery(checkpoints, speaker_id, delivery):
    """Never silently substitute another speaker or an unavailable style."""
    matches = [item for item in checkpoints if item['speaker_id'] == speaker_id
               and item.get('delivery', 'natural') == delivery]
    if len(matches) != 1:
        raise ValueError('Requested speaker and delivery combination is unavailable')
    return matches[0]
