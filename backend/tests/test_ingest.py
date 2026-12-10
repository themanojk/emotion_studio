"""Build results -> contract clips: audio files, checksums, suggestions, speakers, rebuilds, edits."""

import json

import soundfile as sf
from sqlalchemy import func, select

from emotion_clips.dataset.audio import sha256_file
from emotion_clips.dataset.contract import validate
from emotion_clips.dataset.package import data_abs
from emotion_clips.dataset.records import to_record
from emotion_clips.dataset.review import Span, set_spans
from emotion_clips.db import Clip, Moment, Source, Speaker, session_scope
from emotion_clips.db.ingest import apply_edits, record_build, record_marks
from emotion_clips.db.repo import add_source, start_run
from helpers import make_wav

ROWS = [
    {
        "id": "talk_00001020",
        "speaker": "spk_001",
        "speaker_name": "",
        "transcript": "हाँ ठीक है चलो",
        "laugh_count": 1,
        "laugh_peak": 0.31,
        "asr_confidence": 0.82,
        "asr_engine": "vosk",
        "other_speech": 0.0,
        "source_start": 10.2,
        "source_end": 16.7,
        "laughs": [
            {
                "start": 3.0,
                "end": 3.8,
                "peak": 0.31,
                "marked_at": 13.3,
                "owner_confidence": 0.9,
                "ambiguous": False,
                "type": "laugh",
            }
        ],
        "words": [
            {"start": 0.1, "end": 0.4, "word": "हाँ", "probability": 0.9},
            {"start": 0.5, "end": 0.9, "word": "ठीक", "probability": 0.8},
        ],
    },
    {
        "id": "talk_00004100",
        "speaker": "spk_002",
        "speaker_name": "Anita",
        "transcript": "क्या बात है",
        "laugh_count": 1,
        "laugh_peak": 0.12,
        "asr_engine": "whisper",
        "source_start": 41.0,
        "source_end": 45.0,
        "laughs": [
            {
                "start": 0.4,
                "end": 1.6,
                "peak": 0.12,
                "marked_at": 41.5,
                "owner_confidence": 0.6,
                "ambiguous": True,
                "type": "speech_laugh",
            }
        ],
        "words": [],
    },
    {
        "id": "talk_00006000",
        "speaker": "spk_001",
        "transcript": "आज हम बात करेंगे",
        "laugh_count": 0,
        "source_start": 60.0,
        "source_end": 65.0,
        "laughs": [],
        "words": [],
    },
]


def write_build(folder, rel_name, rows=ROWS):
    folder.mkdir(exist_ok=True)
    text = "".join(json.dumps({**r, "source_file": rel_name}, ensure_ascii=False) + "\n" for r in rows)
    (folder / "metadata.jsonl").write_text(text)


def make_source(s, tmp_path, seconds=70, tenant=None, project="default"):
    """A stereo 44.1 kHz recording, like most podcast sources."""
    f = make_wav(tmp_path / "talk.wav", seconds=seconds, sr=44100, channels=2)
    src, _ = add_source(s, f, project=project, tenant=tenant)
    return src


def test_build_writes_contract_clips(url, tmp_path):
    build = tmp_path / "build"
    write_build(build, "talk.wav")
    with session_scope(url) as s:
        src = make_source(s, tmp_path)
        run = start_run(s, "build", src)
        record_marks(s, src, {13.32: True, 41.49: True}, reviewer="Mk", run_id=run.id)
        record_marks(s, src, {25.0: False}, reviewer="Mk")
        counts = record_build(s, src, build, "talk.wav", run.id)
        assert counts == {
            "new": 3,
            "updated": 0,
            "kept_reviewed": 0,
            "duplicates": 0,
            "near_duplicates": 0,
            "removed": 0,
            "with_suggestion": 2,
        }

    with session_scope(url) as s:
        clips = s.scalars(select(Clip).order_by(Clip.seq)).all()
        assert [c.display_number for c in clips] == ["1-1", "1-2", "1-3"]
        c = clips[0]
        assert c.uid.startswith("source-") and c.uid.endswith("-speakerturn-0010200-0016700")
        # derived: 24 kHz mono PCM 16; archive: native 44.1 kHz stereo FLAC PCM 24
        wav, flac = sf.info(str(data_abs(c.wav_path))), sf.info(str(data_abs(c.archive_path)))
        assert (wav.samplerate, wav.channels, wav.subtype) == (24000, 1, "PCM_16")
        assert (flac.samplerate, flac.channels, flac.subtype, flac.format) == (44100, 2, "PCM_24", "FLAC")
        assert abs(wav.duration - 6.5) < 0.01 and c.duration_s == 6.5
        assert sha256_file(data_abs(c.wav_path)) == c.wav_sha256
        assert "Stereo arithmetic average to mono; not source separation" in c.transformations
        assert c.peak_dbfs is not None and c.peak_dbfs < 0 and c.clipped_sample_fraction == 0.0
        assert data_abs(c.wav_path).name == "1-1-24k.wav"
        # machine output only: suggestions, draft text, proposed speaker; nothing reviewed
        assert c.machine_suggestions == [
            {
                "start_seconds": 3.0,
                "end_seconds": 3.8,
                "label": "laughter_candidate",
                "origin": "PANNs CNN14",
                "reviewed": False,
            }
        ]
        assert c.words[0] == {
            "start_seconds": 0.1,
            "end_seconds": 0.4,
            "text": "हाँ",
            "probability": 0.9,
            "origin": "Vosk automatic alignment",
        }
        assert c.speaker.key == "spk_001" and c.speaker_status == "unreviewed"
        rec = to_record(c)
        assert validate(rec) == []
        assert rec["speaker"]["speaker_id"] is None  # not exported until a reviewer confirms it
        assert rec["delivery"]["reviewed_spans"] == [] and rec["review"]["status"] == "draft"
        assert rec["quality"]["intelligible"] is None and rec["transcript"]["verbatim_text"] is None
        # moments: human answers kept, laughs linked, nothing auto-accepted
        assert s.scalar(select(func.count(Moment.id))) == 3
        m = s.scalar(select(Moment).where(Moment.peak_ms == 41500))
        assert m.decision == "accepted" and m.owner_ambiguous and len(clips[1].moments) == 1
        assert {sp.key: sp.name for sp in s.scalars(select(Speaker))} == {"spk_001": None, "spk_002": "Anita"}
        assert clips[2].machine_suggestions == []


def test_rebuild_reuses_drafts_keeps_reviewed_and_preserves_absent_clips(url, tmp_path, data_dir):
    build = tmp_path / "build"
    write_build(build, "talk.wav")
    with session_scope(url) as s:
        src = make_source(s, tmp_path)
        record_build(s, src, build, "talk.wav", start_run(s, "build", src).id)
        sid = src.id
    with session_scope(url) as s:  # someone labels clip 1-2
        c = s.scalar(select(Clip).where(Clip.seq == 2))
        set_spans(s, c, [Span("speaker_laughing_words", 0.4, 1.6, "moderate")], None)
    write_build(build, "talk.wav", ROWS[:2])  # the new build no longer finds the third clip
    with session_scope(url) as s:
        src = s.get(Source, sid)
        counts = record_build(s, src, build, "talk.wav", start_run(s, "build", src).id)
        assert counts["duplicates"] == 1 and counts["kept_reviewed"] == 1 and counts["removed"] == 0
    with session_scope(url) as s:
        clips = s.scalars(select(Clip).order_by(Clip.seq)).all()
        assert [c.seq for c in clips] == [1, 2, 3]
        assert clips[1].revision == 2 and clips[1].spans[0].label == "speaker_laughing_words"
        assert (data_dir / "library/littra/default/audio/1-3-24k.wav").exists()


def test_rebuild_with_nearly_the_same_times_adds_no_twin(url, tmp_path, data_dir):
    """A rebuild that cuts the same moment a little differently keeps the clip already there."""
    build = tmp_path / "build"
    write_build(build, "talk.wav")
    with session_scope(url) as s:
        src = make_source(s, tmp_path)
        record_build(s, src, build, "talk.wav", start_run(s, "build", src).id)
        sid = src.id
        old_uid = s.scalar(select(Clip.uid).where(Clip.seq == 1))
    nearly = [{**ROWS[0], "id": "talk_00001040", "source_start": 10.4, "source_end": 16.1}, *ROWS[1:]]
    write_build(build, "talk.wav", nearly)
    with session_scope(url) as s:
        src = s.get(Source, sid)
        counts = record_build(s, src, build, "talk.wav", start_run(s, "build", src).id)
        assert counts["new"] == 0 and counts["near_duplicates"] == 1 and counts["duplicates"] == 2
    with session_scope(url) as s:
        clips = s.scalars(select(Clip).order_by(Clip.seq)).all()
        assert [c.display_number for c in clips] == ["1-1", "1-2", "1-3"] and clips[0].uid == old_uid


def test_rebuild_with_shifted_times_preserves_both_intervals(url, tmp_path, data_dir):
    build = tmp_path / "build"
    write_build(build, "talk.wav")
    with session_scope(url) as s:
        src = make_source(s, tmp_path)
        record_build(s, src, build, "talk.wav", start_run(s, "build", src).id)
        sid = src.id
        old_uid = s.scalar(select(Clip.uid).where(Clip.seq == 1))
    shifted = [{**ROWS[0], "id": "talk_00001400", "source_start": 14.0, "source_end": 19.7}, *ROWS[1:]]
    write_build(build, "talk.wav", shifted)
    with session_scope(url) as s:
        src = s.get(Source, sid)
        counts = record_build(s, src, build, "talk.wav", start_run(s, "build", src).id)
        assert counts["new"] == 1 and counts["duplicates"] == 2 and counts["removed"] == 0
    with session_scope(url) as s:
        clips = s.scalars(select(Clip).order_by(Clip.seq)).all()
        assert [c.display_number for c in clips] == ["1-1", "1-2", "1-3", "1-4"]
        assert clips[0].uid == old_uid
        c = clips[3]
        assert c.uid != old_uid and c.uid.endswith("-speakerturn-0014000-0019700")
        assert (c.start_s, c.end_s, c.duration_s) == (14.0, 19.7, 5.7)
        assert (
            data_abs(c.wav_path).name == "1-4-24k.wav" and sha256_file(data_abs(c.wav_path)) == c.wav_sha256
        )


def test_two_rows_for_one_moment_make_one_clip(url, tmp_path):
    """A marked run and a later full scan leave two rows for one moment in the build folder:
    nearly the same span is one clip; a row overlapping only partly is a clip of its own."""
    build = tmp_path / "build"
    rescan = {**ROWS[0], "id": "talk_00001040", "source_start": 10.4, "source_end": 16.1}
    partly = {**ROWS[0], "id": "talk_00001400", "source_start": 14.0, "source_end": 19.7}
    write_build(build, "talk.wav", [*ROWS, rescan, partly])
    with session_scope(url) as s:
        src = make_source(s, tmp_path)
        counts = record_build(s, src, build, "talk.wav", start_run(s, "build", src).id)
        assert counts["new"] == 4 and counts["near_duplicates"] == 1
        assert s.scalar(select(func.count(Clip.id))) == 4


def test_overlap_with_reviewed_clip_keeps_it(url, tmp_path):
    build = tmp_path / "build"
    write_build(build, "talk.wav")
    with session_scope(url) as s:
        src = make_source(s, tmp_path)
        record_build(s, src, build, "talk.wav", start_run(s, "build", src).id)
        sid = src.id
    with session_scope(url) as s:
        c = s.scalar(select(Clip).where(Clip.seq == 1))
        set_spans(s, c, [Span("speaker_laughing_words", 3.0, 3.8, "moderate")], None)
        reviewed_uid = c.uid
    write_build(build, "talk.wav", [{**ROWS[0], "source_start": 14.0, "source_end": 19.7}, *ROWS[1:]])
    with session_scope(url) as s:
        src = s.get(Source, sid)
        counts = record_build(s, src, build, "talk.wav", start_run(s, "build", src).id)
        assert counts["duplicates"] == 2 and counts["new"] == 1 and counts["removed"] == 0
    with session_scope(url) as s:
        clips = s.scalars(select(Clip).order_by(Clip.seq)).all()
        assert len(clips) == 4 and clips[0].uid == reviewed_uid and clips[0].start_s == 10.2


def test_legacy_edits_reject_and_correct_text(url, tmp_path):
    build = tmp_path / "build"
    write_build(build, "talk.wav")
    with session_scope(url) as s:
        src = make_source(s, tmp_path)
        record_build(s, src, build, "talk.wav", None)
        n = apply_edits(
            s,
            {"talk_00001020": {"keep": False}, "talk_00004100": {"tagged": "<laugh> क्या बात है यार"}},
            reviewer="Mk",
        )
        assert n == 2
    with session_scope(url) as s:
        dropped, fixed = s.scalars(select(Clip).where(Clip.seq.in_([1, 2])).order_by(Clip.seq)).all()
        assert dropped.review_status == "rejected" and dropped.rejection_reasons == ["unticked in review"]
        assert fixed.verbatim_text == "क्या बात है यार" and fixed.transcript_status == "corrected"
        assert fixed.draft_text == "क्या बात है" and fixed.revision == 2
