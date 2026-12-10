/** The listening checks of the Quality card (collection rules section 6). */
export const CHECKS = [
  ["intelligible", "Every word is intelligible"],
  ["complete_words", "No cut-off words at the edges"],
  ["single_speaker", "Only one person speaks"],
  ["own_laugh", "The laughter is the speaker's own"],
  ["no_background_or_music", "No background laughter, voices or music"],
  ["no_audible_artifacts", "No audible compression or editing artifacts"],
  ["transcript_correct", "The verbatim transcript matches the audio"],
  ["channel_mix_reviewed", "Both channels checked before the mono mix"],
] as const;

export type Check = (typeof CHECKS)[number][0];
export type CheckValue = boolean | null;
export type QualityValues = Record<Check, CheckValue>;
