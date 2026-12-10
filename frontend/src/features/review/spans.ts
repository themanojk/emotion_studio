import type { ClipRecord, SpanIn } from "../../api/hooks";

export type Label = SpanIn["label"];
export type Intensity = NonNullable<SpanIn["intensity"]>;

/** The four reviewed delivery labels (collection rules section 5), their keys and colours. */
export const LABELS: { label: Label; name: string; key: string; colour: string }[] = [
  { label: "neutral", name: "Neutral", key: "1", colour: "rgba(59, 130, 246, 0.30)" },
  {
    label: "speaker_smiling",
    name: "Speaker smiling",
    key: "2",
    colour: "rgba(234, 179, 8, 0.35)",
  },
  {
    label: "speaker_laughing_words",
    name: "Speaker laughing words",
    key: "3",
    colour: "rgba(249, 115, 22, 0.35)",
  },
  {
    label: "standalone_laughter",
    name: "Standalone laughter",
    key: "4",
    colour: "rgba(219, 39, 119, 0.30)",
  },
];
export const UNLABELLED_COLOUR = "rgba(115, 115, 115, 0.30)";
export const INTENSITIES: Intensity[] = ["subtle", "moderate", "strong"];

/** A span being edited. `label` is null right after it is drawn, until the reviewer picks one. */
export type DraftSpan = {
  key: string;
  label: Label | null;
  start_s: number;
  end_s: number;
  intensity: Intensity | null;
};

let counter = 0;
export function newKey(): string {
  counter += 1;
  return `s${counter}`;
}

export function fromRecord(rec: ClipRecord): DraftSpan[] {
  return rec.delivery.reviewed_spans.map((s) => ({
    key: newKey(),
    label: s.label,
    start_s: s.start_seconds,
    end_s: s.end_seconds,
    intensity: s.intensity ?? null,
  }));
}

export function sorted(spans: DraftSpan[]): DraftSpan[] {
  return [...spans].sort((a, b) => a.start_s - b.start_s);
}

/** The first pair of spans that overlap, if any (touching ends are fine). */
export function findOverlap(spans: DraftSpan[]): [DraftSpan, DraftSpan] | null {
  const s = sorted(spans);
  for (let i = 1; i < s.length; i++) {
    const a = s[i - 1];
    const b = s[i];
    if (a && b && b.start_s < a.end_s - 1e-3) return [a, b];
  }
  return null;
}

/** Seconds covered by spans; the rest of the clip is unknown, not neutral. */
export function covered(spans: DraftSpan[]): number {
  return spans.reduce((t, s) => t + (s.end_s - s.start_s), 0);
}

export function round3(x: number): number {
  return Math.round(x * 1000) / 1000;
}

/** The PUT body. Every span must have a label first. */
export function toBody(spans: DraftSpan[]): SpanIn[] {
  return sorted(spans).map((s) => {
    if (!s.label) throw new Error("every span needs a label");
    return {
      label: s.label,
      start_s: round3(s.start_s),
      end_s: round3(s.end_s),
      intensity: s.intensity,
    };
  });
}

export function sameSpans(a: DraftSpan[], b: DraftSpan[]): boolean {
  const key = (s: DraftSpan) =>
    `${s.label}|${round3(s.start_s)}|${round3(s.end_s)}|${s.intensity ?? ""}`;
  return sorted(a).map(key).join(",") === sorted(b).map(key).join(",");
}

export function labelInfo(label: Label | null) {
  return LABELS.find((l) => l.label === label);
}
