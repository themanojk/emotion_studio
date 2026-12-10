"""Review gates, export layout, import, and round trips (ours and the reference package)."""

import json
import zipfile
from pathlib import Path

import pytest
from sqlalchemy import select

from emotion_clips.core.settings import REPO_ROOT
from emotion_clips.dataset.audio import sha256_file
from emotion_clips.dataset.contract import eligibility_problems, field_contract, validate
from emotion_clips.dataset.package import PackageError, export_package, import_package
from emotion_clips.dataset.records import to_record
from emotion_clips.dataset.review import (
    ReviewError,
    Span,
    confirm_speaker,
    set_quality,
    set_review,
    set_rights,
    set_spans,
    set_transcript,
)
from emotion_clips.db import DELIVERY_LABELS, Clip, ClipRevision, User, session_scope
from emotion_clips.db.ingest import record_build
from emotion_clips.db.repo import start_run
from test_ingest import make_source, write_build

REFERENCE = REPO_ROOT / "data" / "reference-package"
ALL_CHECKS = dict(
    intelligible=True,
    complete_words=True,
    single_speaker=True,
    own_laugh=True,
    no_background_or_music=True,
    no_audible_artifacts=True,
    transcript_correct=True,
    channel_mix_reviewed=True,
)


def built(url, tmp_path):
    write_build(tmp_path / "build", "talk.wav")
    with session_scope(url) as s:
        src = make_source(s, tmp_path)
        record_build(s, src, tmp_path / "build", "talk.wav", start_run(s, "build", src).id)


def approve_fully(s, clip):
    mk = s.scalar(select(User).where(User.handle == "rev-mk"))
    a1 = s.scalar(select(User).where(User.handle == "rev-a1"))
    set_spans(s, clip, [Span("neutral", 0.0, 2.9), Span("speaker_laughing_words", 2.9, 4.0, "moderate")], mk)
    set_transcript(s, clip, mk, "हाँ ठीक है, चलो", ["hi"])
    confirm_speaker(s, clip, mk, clip.speaker_id)
    set_quality(s, clip, mk, **ALL_CHECKS)
    set_rights(s, clip, mk, "approved", "permission-0001", "TTS research and training")
    set_review(s, clip, mk, "approved", split="train")
    return set_review(s, clip, a1, "approved", second=True)


def test_contract_vocabulary_matches_config():
    fc = field_contract()
    assert tuple(fc["delivery_labels"]) == DELIVERY_LABELS
    assert fc["version"] == "aayam-expressive-1.0"


def test_review_gates_and_revisions(url, tmp_path):
    built(url, tmp_path)
    with session_scope(url) as s:
        c = s.scalar(select(Clip).where(Clip.seq == 1))
        with pytest.raises(ReviewError, match="overlap"):
            set_spans(s, c, [Span("neutral", 0, 2), Span("speaker_smiling", 1.5, 3)], None)
        with pytest.raises(ReviewError, match="outside"):
            set_spans(s, c, [Span("neutral", 0, 9)], None)
        with pytest.raises(ReviewError, match="unknown label"):
            set_spans(s, c, [Span("happy", 0, 1)], None)
        with pytest.raises(ReviewError, match="reason"):
            set_review(s, c, None, "rejected")
        set_review(s, c, None, "approved")
        assert not c.training_eligible  # approval alone is not enough
        c = approve_fully(s, c)
        assert c.training_eligible and c.revision == 9
        assert len(s.scalars(select(ClipRevision).where(ClipRevision.clip_id == c.id)).all()) == 8
        set_rights(s, c, None, "pending")
        assert not c.training_eligible


def test_expressive_spans_need_a_different_second_listener(url, tmp_path):
    built(url, tmp_path)
    with session_scope(url) as s:
        c = approve_fully(s, s.scalar(select(Clip).where(Clip.seq == 1)))
        assert c.training_eligible and eligibility_problems(to_record(c)) == []
        rec = to_record(c)
        rec["review"]["second_reviewer"] = None
        assert eligibility_problems(rec) == ["expressive span needs a second listener"]
        rec["review"]["second_reviewer"] = rec["review"]["reviewer"]
        assert eligibility_problems(rec) == ["second listener must be a different person"]
        rec["delivery"]["reviewed_spans"] = [{**rec["delivery"]["reviewed_spans"][0], "label": "neutral"}]
        rec["review"]["second_reviewer"] = None
        assert eligibility_problems(rec) == []  # neutral-only clips need one listener


def test_export_layout_and_round_trip(url, tmp_path, data_dir):
    built(url, tmp_path)
    with session_scope(url) as s:
        approve_fully(s, s.scalar(select(Clip).where(Clip.seq == 1)))
        r = export_package(s, tmp_path / "pkg")
        assert r.clips == 3 and r.zip_path and r.zip_path.exists()
        with pytest.raises(PackageError, match="not empty"):
            export_package(s, tmp_path / "pkg")
        only = export_package(s, tmp_path / "eligible", scope="eligible", make_zip=False)
        assert only.clips == 1
    pkg = tmp_path / "pkg"
    names = {p.relative_to(pkg).as_posix() for p in pkg.rglob("*") if p.is_file()}
    assert names == {
        "manifest.jsonl",
        "field-contract.json",
        "collection-rules.txt",
        "index.html",
        *(f"annotations/1-{i}.json" for i in (1, 2, 3)),
        *(f"audio/1-{i}-24k.wav" for i in (1, 2, 3)),
        *(f"audio/1-{i}-archive.flac" for i in (1, 2, 3)),
    }
    lines = (pkg / "manifest.jsonl").read_text(encoding="utf-8").splitlines()
    recs = [json.loads(x) for x in lines]
    for line, rec in zip(lines, recs, strict=True):
        assert validate(rec) == []
        assert line == json.dumps(rec, ensure_ascii=False)  # same serialisation as the reference
        ann = (pkg / "annotations" / f"{rec['display_number']}.json").read_text(encoding="utf-8")
        assert ann == json.dumps(rec, ensure_ascii=False, indent=2) + "\n"
        assert sha256_file(pkg / rec["audio"]["path"]) == rec["audio"]["sha256"]
        assert sha256_file(pkg / rec["audio"]["archive"]["path"]) == rec["audio"]["archive"]["sha256"]
    first = recs[0]
    assert first["review"]["training_eligible"] and first["speaker"]["speaker_id"] == "spk_001"
    assert first["review"]["reviewer"] == "rev-mk" and first["review"]["second_reviewer"] == "rev-a1"
    assert [sp["label"] for sp in first["delivery"]["reviewed_spans"]] == [
        "neutral",
        "speaker_laughing_words",
    ]
    assert "mk@littra.local" not in (pkg / "manifest.jsonl").read_text()  # reviewers are pseudonymous
    html = (pkg / "index.html").read_text(encoding="utf-8")
    assert "Clip 1-1" in html and "audio/1-3-archive.flac" in html
    assert "manifest.jsonl" in zipfile.ZipFile(r.zip_path).namelist()

    # import into another project and export again: the manifest is byte-for-byte the same
    with session_scope(url) as s:
        counts = import_package(s, pkg, project="copy")
        assert counts == {"records": 3, "new": 3, "updated": 0, "sources": 1}
        again = export_package(s, tmp_path / "again", project="copy", make_zip=False)
        assert again.clips == 3
    assert (tmp_path / "again/manifest.jsonl").read_bytes() == (pkg / "manifest.jsonl").read_bytes()


def test_export_refuses_changed_audio(url, tmp_path, data_dir):
    built(url, tmp_path)
    Path(data_dir / "library/littra/default/audio/1-2-24k.wav").write_bytes(b"tampered")
    with session_scope(url) as s, pytest.raises(PackageError, match="changed since"):
        export_package(s, tmp_path / "pkg")


def test_import_rejects_bad_records(url, tmp_path):
    built(url, tmp_path)
    with session_scope(url) as s:
        export_package(s, tmp_path / "pkg", make_zip=False)
    m = tmp_path / "pkg/manifest.jsonl"
    rec = json.loads(m.read_text(encoding="utf-8").splitlines()[0])
    rec["delivery"]["reviewed_spans"] = [
        {
            "start_seconds": 0,
            "end_seconds": 2,
            "label": "neutral",
            "intensity": None,
            "reviewer": "x",
            "reviewed_at": "2026-12-10T00:00:00Z",
        },
        {
            "start_seconds": 1,
            "end_seconds": 3,
            "label": "neutral",
            "intensity": None,
            "reviewer": "x",
            "reviewed_at": "2026-12-10T00:00:00Z",
        },
    ]
    m.write_text(json.dumps(rec, ensure_ascii=False) + "\n", encoding="utf-8")
    with session_scope(url) as s, pytest.raises(PackageError, match="overlap"):
        import_package(s, tmp_path / "pkg", project="copy")


@pytest.mark.skipif(not (REFERENCE / "manifest.jsonl").exists(), reason="data/reference-package not present")
def test_reference_package_round_trip(url, tmp_path):
    """The package Mk provided imports cleanly and exports back to the identical manifest,
    annotations and audio."""
    with session_scope(url) as s:
        counts = import_package(s, REFERENCE, project="reference")
        assert counts["records"] == 3
        export_package(s, tmp_path / "out", project="reference", make_zip=False)
    out = tmp_path / "out"
    assert (out / "manifest.jsonl").read_bytes() == (REFERENCE / "manifest.jsonl").read_bytes()
    for ann in (REFERENCE / "annotations").glob("*.json"):
        assert (out / "annotations" / ann.name).read_bytes() == ann.read_bytes()
    for audio in (REFERENCE / "audio").iterdir():
        assert sha256_file(out / "audio" / audio.name) == sha256_file(audio)
