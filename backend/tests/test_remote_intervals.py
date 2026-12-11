import itertools

import pytest

from emotion_clips.core.remote_contract import AnalysisOptions, Interval, clip_id
from emotion_clips.pipeline.remote import annotate_event, plan_clips, single_speaker_intervals


def turn(start, end, speaker):
    return Interval(start_ms=start, end_ms=end, speaker=speaker)


def test_sweep_excludes_overlap_but_not_duplicate_same_speaker_tracks():
    turns = [turn(0, 10000, "A"), turn(1000, 3000, "A"), turn(4000, 6000, "B"), turn(10000, 12000, "B")]
    spans = single_speaker_intervals(turns)
    assert [(s.start_ms, s.end_ms, s.speaker) for s in spans] == [
        (0, 4000, "A"),
        (6000, 10000, "A"),
        (10000, 12000, "B"),
    ]
    guarded = single_speaker_intervals(turns, 100)
    assert guarded[0].start_ms == 100 and guarded[0].end_ms == 3900


def test_no_speech_and_tiny_segments():
    assert single_speaker_intervals([]) == []
    assert single_speaker_intervals([turn(0, 100, "A")], 100) == []


def test_event_owner_unknown_outside_speech_and_at_speaker_changes():
    turns = [turn(0, 2000, "A"), turn(2000, 3000, "B")]
    assert annotate_event(turn(500, 900, None), turns).speaker == "A"
    assert annotate_event(turn(3500, 4000, None), turns).speaker is None
    changing = annotate_event(turn(1800, 2200, None), turns)
    assert changing.speaker is None and not changing.overlap
    overlap = annotate_event(turn(500, 2000, None), [*turns, turn(1000, 1800, "B")])
    assert overlap.overlap and overlap.speaker is None


def test_clip_lengths_and_original_offsets():
    options = AnalysisOptions(diarization_model="test", vosk_model="test", categories_sha256="test")
    spans = plan_clips([turn(1000, 92000, "A")], options)
    assert spans[0].start_ms == 1000 and spans[-1].end_ms == 92000
    assert all(1000 <= s.end_ms - s.start_ms <= 30000 for s in spans)
    assert all(a.end_ms == b.start_ms for a, b in itertools.pairwise(spans))
    assert clip_id("a", 1000, 2000) != clip_id("b", 1000, 2000)
    assert clip_id("a", 1000, 2000) == clip_id("a", 1000, 2000)


def test_invalid_interval():
    with pytest.raises(ValueError):
        turn(2000, 1000, "A")
