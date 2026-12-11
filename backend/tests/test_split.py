"""Speaker split: solo stretches cut at pauses into clips of one voice, laughs and smiles suggested,
and (with automatic approval) the suggestions become the clip's delivery spans."""

import numpy as np
from sqlalchemy import func, select

from emotion_clips.dataset.auto import auto_approve_clips
from emotion_clips.db import Clip, session_scope
from emotion_clips.db.ingest import record_build
from emotion_clips.db.models import Moment, Speaker
from emotion_clips.db.repo import start_run
from emotion_clips.pipeline.detect import SED_FPS
from emotion_clips.pipeline.split import SplitOptions, clip_rows, cut_at_pauses, solo_pieces
from test_ingest import make_source, write_build


def _words(spec):
    """[(start, end), ...] -> word dicts."""
    return [{"start": a, "end": b, "word": f"w{i}", "probability": 0.9} for i, (a, b) in enumerate(spec)]


def test_solo_pieces_leave_out_overlapping_speech():
    turns = [
        {"start": 0.0, "end": 10.0, "speaker": "A"},
        {"start": 10.2, "end": 14.0, "speaker": "A"},  # joined with the first
        {"start": 6.0, "end": 7.0, "speaker": "B"},  # B talks over A
        {"start": 15.0, "end": 20.0, "speaker": "B"},
    ]
    got = [(p["speaker"], round(p["start"], 2), round(p["end"], 2)) for p in solo_pieces(turns, 0.1)]
    # both voices at once is nobody's clean clip: B's interjection goes, and A's speech around it
    assert got == [("A", 0.0, 5.9), ("A", 7.1, 14.0), ("B", 15.0, 20.0)]


def test_cut_at_pauses():
    o = SplitOptions(target_s=4.0, max_s=8.0, min_s=1.0, min_words=2)
    words = _words([(0.0, 0.5), (0.6, 1.5), (1.6, 4.2), (4.6, 5.0), (5.1, 5.5), (7.0, 7.4), (7.5, 8.0)])
    clips = [(round(a, 2), round(b, 2), len(g)) for a, b, g in cut_at_pauses(words, 0.0, 9.0, o)]
    # past 4 s, the 0.4 s pause ends the first clip; the 1.5 s gap ends the second
    assert clips == [(0.0, 4.45, 3), (4.45, 5.75, 2), (6.85, 8.25, 2)]
    assert cut_at_pauses(_words([(0.0, 0.3)]), 0.0, 9.0, o) == [] and o.stats["too_short"] == 1


def _probs(seconds, laugh_at=(), smile_at=()):
    n = int(seconds * SED_FPS)
    laugh = np.zeros(n, dtype=np.float32)
    for a, b in laugh_at:
        laugh[int(a * SED_FPS) : int(b * SED_FPS)] = 0.5
    for a, b in smile_at:
        laugh[int(a * SED_FPS) : int(b * SED_FPS)] = 0.05  # under the 0.07 threshold, over 40% of it
    return {"laugh": laugh, "music": np.zeros(n), "crowd": np.zeros(n)}


def test_clip_rows_tag_laughing_and_smiling():
    o = SplitOptions(target_s=4.0, min_s=1.0)
    piece = {"start": 0.0, "end": 12.0, "speaker": "A"}
    words = _words([(0.2, 1.0), (1.1, 2.0), (2.1, 4.3), (5.0, 6.0), (6.1, 8.0), (9.5, 10.0), (10.1, 11.0)])
    probs = _probs(12, laugh_at=[(1.2, 1.8)], smile_at=[(6.2, 7.2)])
    rows = clip_rows(piece, words, probs, {}, o)
    assert [(r["source_start"], r["source_end"]) for r in rows] == [(0.05, 4.55), (4.85, 8.25), (9.35, 11.25)]
    first, second, third = rows
    assert first["laughs"] == [{"start": 1.15, "end": 1.75, "peak": 0.5, "type": "speech_laugh"}]
    assert first["smiles"] == []
    assert second["laughs"] == [] and second["smiles"] == [{"start": 1.35, "end": 2.35}]
    assert third["laughs"] == third["smiles"] == []
    assert o.stats == {"clips": 3, "laughing": 1, "smiling": 1, "neutral": 1}

    # someone else laughing in the stretch: not a clean single-speaker clip
    other = {"B": [{"start": 9.6, "end": 10.5, "owner": "B"}]}
    assert len(clip_rows(piece, words, probs, other, SplitOptions(target_s=4.0, min_s=1.0))) == 2


def test_split_rows_become_tagged_clips(url, tmp_path):
    rows = [
        {
            "kind": "split",
            "id": f"split1_{i}",
            "speaker": "src1-voice1",
            "speaker_name": "Voice 1 of #1 (Zakir Khan or Neelesh Mishra?)",
            "transcript": "हाँ ठीक है चलो",
            "source_start": a,
            "source_end": a + 4.0,
            "words": [
                {"start": 0.2, "end": 0.6, "word": "हाँ", "probability": 0.9},
                {"start": 0.7, "end": 1.2, "word": "ठीक", "probability": 0.9},
                {"start": 1.3, "end": 2.0, "word": "है", "probability": 0.9},
            ],
            "laughs": laughs,
            "smiles": smiles,
        }
        for i, (a, laughs, smiles) in enumerate(
            [
                (2.0, [{"start": 0.5, "end": 1.0, "peak": 0.4, "type": "speech_laugh"}], []),
                (10.0, [], [{"start": 1.0, "end": 2.0}]),
                (20.0, [], []),
            ]
        )
    ]
    write_build(tmp_path / "split", "talk.wav", rows)
    with session_scope(url) as s:
        src = make_source(s, tmp_path)
        run = start_run(s, "split", src)
        counts = record_build(s, src, tmp_path / "split", "talk.wav", run.id)
        assert counts["new"] == 3
        assert s.scalar(select(func.count()).select_from(Moment)) == 0  # tags, not moments to answer
        clips = list(s.scalars(select(Clip).order_by(Clip.start_s)))
        assert [m["label"] for m in clips[1].machine_suggestions] == ["smile_candidate"]
        voice = s.scalar(select(Speaker).where(Speaker.key == "src1-voice1"))
        assert voice.name.startswith("Voice 1") and {c.speaker_id for c in clips} == {voice.id}
        approved, left = auto_approve_clips(s, clips, src.project.tenant_id)
        assert approved == 3 and not left
        # approved in one batch: what was worked out in memory matches the database
        eligible = {c.id: c.training_eligible for c in clips}
        s.expire_all()
        from emotion_clips.dataset.review import problems

        for c in clips:
            assert c.reviewer.handle == c.speaker_reviewer.handle == "auto" and c.revision == 2
            assert all(sp.reviewer.handle == "auto" for sp in c.spans)
            assert eligible[c.id] == (not problems(c))
        assert [[sp.label for sp in c.spans] for c in clips] == [
            ["speaker_laughing_words"],
            ["speaker_smiling"],
            ["neutral"],
        ]


def test_aac_named_mp3_is_decoded_by_what_it_is(tmp_path):
    """YouTube audio is often AAC in an MP4 container; saved as .mp3, libsndfile "reads" a few
    garbage frames without an error. It must be decoded in full by ffmpeg."""
    import subprocess

    from emotion_clips.dataset.audio import load_native
    from emotion_clips.db.repo import probe
    from emotion_clips.pipeline.audio import foreign_container, load_audio

    m4a = tmp_path / "talk.mp3"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=220:duration=3", "-ac", "2",
         "-c:a", "aac", "-f", "mp4", str(m4a)],
        check=True,
    )  # fmt: skip
    assert foreign_container(m4a)
    y, sr = load_audio(m4a)
    assert abs(len(y) / sr - 3.0) < 0.1
    native = load_native(m4a)
    assert native.samples.shape[1] == 2 and abs(len(native.samples) / native.sample_rate - 3.0) < 0.1
    assert abs(probe(m4a)["duration_s"] - 3.0) < 0.1


def test_saving_in_batches_skips_what_is_already_saved(url, tmp_path):
    rows = [
        {"kind": "split", "id": f"split1_{i}", "speaker": "v1", "speaker_name": "Voice 1",
         "transcript": "हाँ", "source_start": a, "source_end": a + 3.0, "words": [], "laughs": [],
         "source_file": "talk.wav"}
        for i, a in enumerate((2.0, 10.0, 20.0))
    ]  # fmt: skip
    write_build(tmp_path / "split", "talk.wav", rows)
    with session_scope(url) as s:
        src = make_source(s, tmp_path)
        run = start_run(s, "split", src)
        assert record_build(s, src, tmp_path / "split", "talk.wav", run.id, rows=rows[:2])["new"] == 2
    with session_scope(url) as s:  # after a restart: the whole list again
        src = s.get(type(src), src.id)
        counts = record_build(s, src, tmp_path / "split", "talk.wav", None, rows=rows)
        assert counts["new"] == 1 and counts["duplicates"] == 2
        assert s.scalar(select(func.count()).select_from(Clip)) == 3


def test_saved_transcripts_survive_a_cut_off_line(tmp_path):
    from emotion_clips.services.split import _read_transcripts

    f = tmp_path / "split-asr-vosk.jsonl"
    f.write_text('{"key": "v1@1.00-4.00", "words": [{"word": "हाँ"}]}\n{"key": "v1@5.00-9', encoding="utf-8")
    assert _read_transcripts(f) == {"v1@1.00-4.00": [{"word": "हाँ"}]}


def test_a_laugh_just_after_the_words_stays_in_the_clip():
    """The diarizer leaves laughter out of speech turns: a laugh right after a sentence must be
    taken into the speaker's clip, but never into another speaker's turn."""
    from emotion_clips.pipeline.split import reach_laughs

    o = SplitOptions(min_s=1.0)
    turns = [{"start": 0.0, "end": 4.0, "speaker": "A"}, {"start": 6.0, "end": 9.0, "speaker": "B"}]
    laugh = {"start": 4.2, "end": 6.5, "owner": "A"}  # runs on into B's turn
    pieces = reach_laughs(solo_pieces(turns, o.overlap_margin_s), turns, {"A": [laugh]}, o)
    assert [(p["speaker"], round(p["start"], 2), round(p["end"], 2)) for p in pieces] == [
        ("A", 0.0, 5.9),
        ("B", 6.0, 9.0),
    ]
    words = _words([(0.3, 1.0), (1.1, 2.0), (2.1, 3.8)])
    ((a, b, _),) = cut_at_pauses(words, 0.0, 5.9, o, [laugh])
    assert (round(a, 2), round(b, 2)) == (0.15, 5.9)  # the laugh, up to B's turn


def test_a_split_plan_is_made_the_same_way_here_and_on_a_rented_machine():
    """plan_split: voices by talk time, names, transcripts once per stretch, clip rows with ids."""
    from emotion_clips.pipeline.split import plan_split, stretch_key

    class Words:
        name = "vosk"
        calls = 0

        def words(self, y, sr):
            Words.calls += 1
            n = len(y) / sr
            return _words([(t, t + 0.4) for t in np.arange(0.1, n - 0.5, 0.5)])

    sr = 16000
    y = np.zeros(sr * 40, dtype=np.float32)
    raw = [(0.0, 9.0, "B"), (10.0, 34.0, "A"), (35.0, 40.0, "B")]  # A talks most: voice 1
    heard_now = []
    plan = plan_split(
        raw,
        y,
        sr,
        _probs(40, laugh_at=[(12.0, 12.6)]),
        source_id=7,
        run_id=3,
        names=["Voice 1 of #7", "Voice 2 of #7"],
        detect={"threshold": 0.07, "min_laugh": 0.3, "merge_gap": 0.3},
        asr=Words(),
        threads=2,
        report=lambda *_: None,
        heard={},
        on_heard=lambda key, words: heard_now.append(key),
    )
    assert plan.voices == ["src7-voice1", "src7-voice2"]
    assert [t["speaker"] for t in plan.turns] == ["src7-voice2", "src7-voice1", "src7-voice2"]
    assert plan.rows and all(r["id"].startswith("split3_") for r in plan.rows)
    assert {r["speaker_name"] for r in plan.rows if r["speaker"] == "src7-voice1"} == {"Voice 1 of #7"}
    assert plan.stats["clips"] == len(plan.rows) and plan.stats.get("laughing", 0) >= 1
    assert len(heard_now) == Words.calls  # each stretch is heard once, and kept

    # an earlier attempt's transcripts are reused: nothing is heard again
    before = Words.calls
    again = plan_split(
        raw, y, sr, _probs(40, laugh_at=[(12.0, 12.6)]), source_id=7, run_id=3,
        names=["Voice 1 of #7", "Voice 2 of #7"],
        detect={"threshold": 0.07, "min_laugh": 0.3, "merge_gap": 0.3}, asr=Words(), threads=2,
        report=lambda *_: None,
        heard={k: _words([(t, t + 0.4) for t in np.arange(0.1, 30, 0.5)]) for k in heard_now},
    )  # fmt: skip
    assert Words.calls == before and again.voices == plan.voices
    assert all(stretch_key({"speaker": "x", "start": 1, "end": 2}) == "x@1.00-2.00" for _ in [0])
