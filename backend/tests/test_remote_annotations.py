from emotion_clips.core.remote_contract import Analysis, AnalysisOptions, JobSpec, ObjectRef
from emotion_clips.dataset.contract import validate
from emotion_clips.services.remote_annotations import annotation_record


def test_export_matches_dataset_contract_without_automatic_approval():
    spec = JobSpec(
        job_id="a" * 32,
        tenant_id=1,
        project_id=1,
        source=ObjectRef(uri="gs://voice-emotion/audio/example.mp3", generation=1, size_bytes=10),
        output_uri="gs://voice-emotion/GPU_POC/job",
        authorized_media=True,
        options=AnalysisOptions(diarization_model="test", vosk_model="hi", categories_sha256="b" * 64),
    )
    analysis = Analysis(
        job_id=spec.job_id,
        source=spec.source,
        source_sha256="c" * 64,
        duration_ms=20000,
        turns=[],
        single_speaker=[],
        events=[],
        versions={},
    )
    record = {
        "clip_id": "d" * 64,
        "start_ms": 10000,
        "end_ms": 12000,
        "audio": {"uri": spec.output_uri + "/clips/test.wav", "sha256": "e" * 64},
        "transcript": {"text": "नमस्ते", "words": [{"start": -0.1, "end": 2.1, "word": "नमस्ते", "conf": 0.9}]},
        "events": [{"start_ms": 9500, "end_ms": 10500, "kind": "laughter"}],
    }
    output = annotation_record(spec, analysis, record, 1)
    assert validate(output) == []
    assert output["audio"]["sample_rate_hz"] == 16000
    assert output["audio"]["archive"] is None
    assert output["audio"]["path"] == "clips/test.wav"
    assert output["transcript"]["words"][0]["start_seconds"] == 0
    assert output["transcript"]["words"][0]["end_seconds"] == 2
    assert output["delivery"]["machine_suggestions"][0]["end_seconds"] == 0.5
    assert output["speaker"]["speaker_id"] is None
    assert output["language"]["verified"] is None
    assert output["transcript"]["verbatim_text"] is None
    assert output["review"]["status"] == "draft"
    assert not output["review"]["training_eligible"]
    assert output["quality"]["single_speaker"] is None
