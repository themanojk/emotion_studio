"""Dataset numbers: unions of intervals, never double counting, unknown is not neutral."""

from sqlalchemy import select

from emotion_clips.dataset.intervals import subtract, total, union
from emotion_clips.dataset.report import summary
from emotion_clips.dataset.review import Span, set_review, set_spans
from emotion_clips.db import Clip, Moment, session_scope
from emotion_clips.db.ingest import record_build
from emotion_clips.db.repo import start_run
from test_ingest import ROWS, make_source, write_build


def test_intervals():
    assert union([(5, 6), (0, 2), (1, 3)]) == [(0, 3), (5, 6)]
    assert total([(0, 2), (1, 3), (10, 11)]) == 4
    assert subtract([(0, 10)], [(2, 3), (5, 12)]) == [(0, 2), (3, 5)]


def test_summary_counts_reviewed_time_once(url, tmp_path):
    overlapping = {**ROWS[1], "id": "talk_00004350", "source_start": 43.5, "source_end": 47.5}
    write_build(tmp_path / "build", "talk.wav", [*ROWS, overlapping])
    with session_scope(url) as s:
        src = make_source(s, tmp_path)
        record_build(s, src, tmp_path / "build", "talk.wav", start_run(s, "build", src).id)
    with session_scope(url) as s:
        a, b, c, d = s.scalars(select(Clip).order_by(Clip.seq)).all()
        # clip a (10.2-16.7): 2 s of laughing words; clips b (41-45) and d (43.5-47.5) overlap by 1.5 s
        # (less than half, so they stay two clips; more would make them one)
        set_spans(s, a, [Span("speaker_laughing_words", 3.0, 5.0)], None)
        set_spans(s, b, [Span("neutral", 0.0, 4.0)], None)
        set_spans(s, d, [Span("neutral", 0.0, 4.0)], None)
        set_review(s, b, None, "approved")
        set_review(s, c, None, "rejected", ["background laughter"])

    with session_scope(url) as s:
        r = summary(s)
        h = 1 / 3600
        assert r["sources"] == 1 and abs(r["raw_source_hours"] - round(70 * h, 4)) < 1e-9
        assert r["clips"] == 4 and r["clips_by_review_status"] == {"approved": 1, "draft": 2, "rejected": 1}
        # candidate = 6.5 + union(41-45, 43.5-47.5) = 6.5 + 6.5 ; the rejected clip is left out
        assert r["candidate_hours"] == round(13 * h, 4)
        assert r["labels"]["neutral"]["reviewed_hours"] == round(6.5 * h, 4)  # not 8: overlap counted once
        assert r["labels"]["neutral"]["approved_hours"] == round(4 * h, 4)
        assert r["labels"]["speaker_laughing_words"]["reviewed_hours"] == round(2 * h, 4)
        assert r["labels"]["speaker_smiling"]["reviewed_hours"] == 0
        assert r["unreviewed_hours"] == round(4.5 * h, 4)  # clip a minus its 2 s span
        assert r["by_speaker"]["unassigned"]["neutral"] == round(6.5 * h, 4)
        assert r["by_language"]["unverified"]["speaker_laughing_words"] == round(2 * h, 4)
        assert r["training_eligible_clips"] == 0
        assert sum(r["machine_moments"].values()) == s.query(Moment).count()
        assert summary(s, tenant="demo")["clips"] == 0  # other tenants never see this data
