import type { ClipRecord, SpanIn } from "@/api/hooks";
import { LABEL_PALETTE } from "@/lib/labels";

export type Label = SpanIn["label"];
export type Intensity = NonNullable<SpanIn["intensity"]>;

/** The four reviewed delivery labels with their keys and theme colours (see lib/labels.ts). */
export const LABELS: { label: Label; name: string; key: string; colour: string }[] =
  LABEL_PALETTE.map((l) => ({ ...l }));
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

/** Unsaved spans to start a review from: the saved reviewed spans, else one span per laughter
 * suggestion. A laughter suggestion with recognised words inside it is guessed as "speaker
 * laughing words", one without as "standalone laughter"; a smile suggestion as "speaker smiling". Nothing here is saved until a person saves it. */
export function initialSpans(rec: ClipRecord): { spans: DraftSpan[]; fromSuggestion: boolean } {
  if (rec.delivery.reviewed_spans.length > 0)
    return { spans: fromRecord(rec), fromSuggestion: false };
  const words = rec.transcript.words;
  const spans = rec.delivery.machine_suggestions.map((m) => {
    if (m.label === "smile_candidate")
      return {
        key: newKey(),
        label: "speaker_smiling" as Label,
        start_s: Math.max(0, m.start_seconds),
        end_s: Math.min(rec.audio.duration_seconds, m.end_seconds),
        intensity: null,
      };
    const spoken = words.some((w) => {
      const mid = (w.start_seconds + w.end_seconds) / 2;
      return mid > m.start_seconds && mid < m.end_seconds;
    });
    return {
      key: newKey(),
      label: (spoken ? "speaker_laughing_words" : "standalone_laughter") as Label,
      start_s: Math.max(0, m.start_seconds),
      end_s: Math.min(rec.audio.duration_seconds, m.end_seconds),
      intensity: null,
    };
  });
  // overlapping suggestions would be refused on save: keep the first of any overlapping pair
  const kept: DraftSpan[] = [];
  for (const s of sorted(spans)) if (!findOverlap([...kept, s])) kept.push(s);
  return { spans: kept, fromSuggestion: kept.length > 0 };
}

/** The spans "Approve as heard" saves: the ones on screen, else the whole clip as neutral. */
export function spansForApproval(spans: DraftSpan[], duration: number): DraftSpan[] {
  return spans.length > 0
    ? spans
    : [{ key: "whole", label: "neutral", start_s: 0, end_s: duration, intensity: null }];
}
