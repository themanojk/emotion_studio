/** The four reviewed delivery labels (collection rules section 5): keyboard key and theme colour.
 * One palette for the waveform, legends, badges and the dashboard. */
export const LABEL_PALETTE = [
  { label: "neutral", name: "Neutral", key: "1", colour: "var(--label-neutral)" },
  { label: "speaker_smiling", name: "Speaker smiling", key: "2", colour: "var(--label-smiling)" },
  {
    label: "speaker_laughing_words",
    name: "Speaker laughing words",
    key: "3",
    colour: "var(--label-laughing-words)",
  },
  {
    label: "standalone_laughter",
    name: "Standalone laughter",
    key: "4",
    colour: "var(--label-standalone)",
  },
] as const;

export const SUGGESTION_COLOUR = "var(--suggestion)";
export const UNLABELLED_COLOUR = "var(--muted-foreground)";

export function labelColour(label: string | null | undefined): string {
  return LABEL_PALETTE.find((l) => l.label === label)?.colour ?? UNLABELLED_COLOUR;
}

/** A translucent fill of a palette colour, for regions and swatches. */
export function tint(colour: string, percent: number): string {
  return `color-mix(in oklch, ${colour} ${percent}%, transparent)`;
}
