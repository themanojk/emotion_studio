import type { ClipDetail, ClipSummary } from "../../api/hooks";

/** A clip as the API returns it: one laughter suggestion, one reviewed neutral span. */
export function clipDetail(over: Partial<ClipDetail> = {}): ClipDetail {
  return {
    id: 7,
    prev_id: 6,
    next_id: 8,
    proposed_speaker: { id: 1, key: "spk_001", name: null },
    speakers: [
      { id: 1, key: "spk_001", name: null },
      { id: 2, key: "spk_002", name: "Anita" },
    ],
    eligibility_problems: ["review not approved", "rights not approved"],
    revisions: [],
    record: {
      schema_version: "aayam-expressive-1.0",
      clip_id: "source-522e916d747a-speakerturn-1024870-1035200",
      display_number: "1-1",
      source: {
        source_id: "a".repeat(64),
        file_name: "learn.mp3",
        sha256: "a".repeat(64),
        start_seconds: 1024.87,
        end_seconds: 1035.2,
        acquisition_record_ref: null,
        original_unchanged: true,
      },
      audio: {
        path: "audio/1-1-24k.wav",
        sha256: "b".repeat(64),
        sample_rate_hz: 24000,
        channels: 1,
        bit_depth: 16,
        duration_seconds: 10.33,
        original_capture_lossy: null,
        archive: {
          path: "audio/1-1-archive.flac",
          sha256: "c".repeat(64),
          sample_rate_hz: 44100,
          channels: 2,
          subtype: "PCM_24",
        },
        transformations: [],
      },
      speaker: { speaker_id: null, assignment_status: "unreviewed", reviewer: null },
      language: { requested: ["hi", "en"], verified: null, script_policy: "Preserve exact words" },
      transcript: {
        draft_text: "मेरा एक छोटा भाई है",
        verbatim_text: null,
        model_text: null,
        status: "automatic_unreviewed",
        normalizer_version: null,
        words: [
          { start_seconds: 0.15, end_seconds: 0.36, text: "मेरा", probability: 1, origin: "Vosk" },
          { start_seconds: 0.36, end_seconds: 0.51, text: "एक", probability: 0.3, origin: "Vosk" },
        ],
      },
      delivery: {
        machine_suggestions: [
          {
            start_seconds: 4.73,
            end_seconds: 6.33,
            label: "laughter_candidate",
            origin: "PANNs CNN14",
            reviewed: false,
          },
        ],
        reviewed_spans: [
          {
            start_seconds: 0,
            end_seconds: 2,
            label: "neutral",
            intensity: null,
            reviewer: "rev-mk",
            reviewed_at: "2026-12-10T04:00:00Z",
          },
        ],
      },
      quality: {
        peak_dbfs: -4.44,
        clipped_sample_fraction: 0,
        short_under_two_seconds: false,
        intelligible: null,
        complete_words: null,
        single_speaker: null,
        own_laugh: null,
        no_background_or_music: null,
        no_audible_artifacts: null,
        transcript_correct: null,
        channel_mix_reviewed: null,
      },
      rights: { status: "pending", evidence_ref: null, permitted_scope: null, expiry: null },
      split: "unassigned",
      review: {
        status: "draft",
        reviewer: null,
        second_reviewer: null,
        reviewed_at: null,
        revision: 3,
        rejection_reasons: [],
        training_eligible: false,
      },
    },
    ...over,
  };
}

export function clipSummary(over: Partial<ClipSummary> = {}): ClipSummary {
  return {
    id: 7,
    display_number: "1-1",
    source_file: "learn.mp3",
    start_s: 1024.87,
    end_s: 1035.2,
    duration_s: 10.33,
    review_status: "draft",
    training_eligible: false,
    suggestions: 1,
    reviewed_spans: 0,
    draft_text: "मेरा एक छोटा भाई है",
    proposed_speaker: { id: 1, key: "spk_001", name: null },
    speaker_confirmed: false,
    source_id: 1,
    verbatim_text: null,
    ...over,
  };
}
