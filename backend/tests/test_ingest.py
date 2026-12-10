"""Build results -> database: moments, clips, speakers, review answers, edits, rebuilds."""

import json

from sqlalchemy import func, select

from emotion_clips.db import Clip, Moment, Speaker, session_scope
from emotion_clips.db.ingest import apply_edits, record_build, record_marks
from emotion_clips.db.repo import add_source, dataset_summary, start_run
from helpers import make_wav as _wav


def _fake_build(folder, rel_name):
    """What clips.py writes for one source: two laughing clips (marked) and one neutral."""
    rows = [
        {
            "id": "talk_00010200",
            "speaker": "spk_001",
            "speaker_name": "",
            "transcript": "हाँ ठीक है चलो",
            "tagged": "हाँ ठीक है <laugh> चलो",
            "tagged_detailed": "हाँ ठीक है <laugh> चलो",
            "duration": 6.5,
            "laugh_count": 1,
            "laugh_peak": 0.31,
            "asr_confidence": 0.82,
            "other_speech": 0.0,
            "source_file": rel_name,
            "source_start": 102.0,
            "source_end": 108.5,
            "laughs": [
                {
                    "start": 3.0,
                    "end": 3.8,
                    "peak": 0.31,
                    "marked_at": 105.1,
                    "owner_confidence": 0.9,
                    "ambiguous": False,
                    "type": "laugh",
                }
            ],
            "words": [],
        },
        {
            "id": "talk_00041000",
            "speaker": "spk_002",
            "speaker_name": "Anita",
            "transcript": "क्या बात है",
            "tagged": "<laugh> क्या बात है",
            "tagged_detailed": "<laughing> क्या बात है </laughing>",
            "duration": 4.0,
            "laugh_count": 1,
            "laugh_peak": 0.12,
            "asr_confidence": 0.7,
            "other_speech": 0.05,
            "source_file": rel_name,
            "source_start": 410.0,
            "source_end": 414.0,
            "laughs": [
                {
                    "start": 0.4,
                    "end": 1.6,
                    "peak": 0.12,
                    "marked_at": 410.5,
                    "owner_confidence": 0.6,
                    "ambiguous": True,
                    "type": "speech_laugh",
                }
            ],
            "words": [],
        },
        {
            "id": "talk_00060000",
            "speaker": "spk_001",
            "speaker_name": "",
            "transcript": "आज हम बात करेंगे",
            "tagged": "आज हम बात करेंगे",
            "tagged_detailed": "आज हम बात करेंगे",
            "duration": 5.0,
            "laugh_count": 0,
            "laugh_peak": 0.0,
            "asr_confidence": 0.9,
            "other_speech": 0.0,
            "source_file": rel_name,
            "source_start": 600.0,
            "source_end": 605.0,
            "laughs": [],
            "words": [],
        },
    ]
    for r in rows:
        r["clip"] = f"clips/{r['speaker']}/{r['id']}.wav"
        (folder / r["clip"]).parent.mkdir(parents=True, exist_ok=True)
        _wav(folder / r["clip"], seconds=r["duration"])
    (folder / "metadata.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))


def test_build_is_recorded_and_rebuild_replaces(url, tmp_path):
    build, lib = tmp_path / "build", tmp_path / "lib"
    build.mkdir()
    _fake_build(build, "talk.wav")
    with session_scope(url) as s:
        src, _ = add_source(s, _wav(tmp_path / "talk.wav", seconds=700))
        run = start_run(s, "build", src)
        # the user said yes to two moments and no to one (marked times differ slightly from the peaks)
        record_marks(s, src, {105.12: True, 410.49: True}, reviewer="Mk", run_id=run.id)
        record_marks(s, src, {250.0: False}, reviewer="Mk")
        counts = record_build(s, src, build, "talk.wav", run.id, library=lib)
        assert counts == {"clips": 2, "neutral": 1, "moments": 0}
        sid = src.id
    with session_scope(url) as s:
        assert s.scalar(select(func.count(Moment.id))) == 3  # no duplicate moments
        m = s.scalar(select(Moment).where(Moment.peak_ms == 410500))
        assert m.decision == "accepted" and m.decided_by == "human" and m.owner_ambiguous
        assert m.start_ms == 410400 and m.end_ms == 411600
        assert s.scalar(select(Moment).where(Moment.start_ms == 250000)).decision == "rejected"
        assert {sp.key: sp.name for sp in s.scalars(select(Speaker))} == {"spk_001": None, "spk_002": "Anita"}
        c = s.scalar(select(Clip).where(Clip.clip_key == "talk_00041000"))
        assert c.emotion == "laugh" and len(c.moments) == 1 and c.events[0]["kind"] == "speech_laugh"
        assert (lib / "clips" / "laugh" / "spk_002" / "talk_00041000.wav").exists()
        d = dataset_summary(s)
        assert d["by_emotion"]["laugh"]["clips"] == 2 and d["by_emotion"]["neutral"]["clips"] == 1
        assert d["moments"]["laugh"] == {"accepted": 2, "rejected": 1}
    with session_scope(url) as s:  # rebuilding the same source does not double the dataset
        from emotion_clips.db import Source

        record_build(s, s.get(Source, sid), build, "talk.wav", None, library=lib)
    with session_scope(url) as s:
        assert s.scalar(select(func.count(Clip.id))) == 3
        assert s.scalar(select(func.count(Moment.id))) == 3


def test_edits_drop_and_fix_text(url, tmp_path):
    build = tmp_path / "build"
    build.mkdir()
    _fake_build(build, "talk.wav")
    with session_scope(url) as s:
        src, _ = add_source(s, _wav(tmp_path / "talk.wav", seconds=700))
        record_build(s, src, build, "talk.wav", None, library=tmp_path / "lib")
        apply_edits(
            s,
            {"talk_00010200": {"keep": False}, "talk_00041000": {"tagged": "<laugh> क्या बात है यार"}},
            reviewer="Mk",
        )
    with session_scope(url) as s:
        dropped = s.scalar(select(Clip).where(Clip.clip_key == "talk_00010200"))
        assert dropped.status == "dropped" and dropped.reviewed_by == "Mk"
        fixed = s.scalar(select(Clip).where(Clip.clip_key == "talk_00041000"))
        assert fixed.edited and fixed.transcript == "क्या बात है यार"
        assert dataset_summary(s)["by_emotion"]["laugh"]["clips"] == 1
