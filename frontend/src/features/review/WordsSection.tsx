import type { ClipRecord } from "@/api/hooks";
import { cn } from "@/lib/utils";

import { Section } from "./Section";

type Props = {
  words: ClipRecord["transcript"]["words"];
  onSeek: (seconds: number) => void;
};

const LOW = 0.5;

/** The draft words with their automatic timings: click a word to hear it. */
export function WordsSection({ words, onSeek }: Props) {
  return (
    <Section
      title="Words"
      id="words-title"
      description={`Automatic alignment, unreviewed. Click a word to play from it; dashed with ? means the recogniser was less than ${LOW * 100}% sure.`}
    >
      {words.length === 0 ? (
        <p className="text-sm text-muted-foreground">No word timings.</p>
      ) : (
        <ul className="flex flex-wrap gap-1.5" lang="hi">
          {words.map((w, i) => {
            const low = w.probability != null && w.probability < LOW;
            return (
              <li key={`${i}-${w.start_seconds}`}>
                <button
                  type="button"
                  onClick={() => onSeek(w.start_seconds)}
                  aria-label={`${w.text.trim()}${low ? " (low confidence)" : ""}, play from ${w.start_seconds.toFixed(2)} s`}
                  title={`${w.start_seconds.toFixed(2)}–${w.end_seconds.toFixed(2)} s${
                    w.probability != null ? `, confidence ${w.probability.toFixed(2)}` : ""
                  }`}
                  className={cn(
                    "rounded-md border px-2 py-0.5 text-sm transition-colors hover:border-primary/50 hover:bg-accent hover:text-accent-foreground focus-visible:ring-3 focus-visible:ring-ring/50 focus-visible:outline-none",
                    low
                      ? "border-dashed border-warning bg-warning/10"
                      : "border-border bg-background",
                  )}
                >
                  {w.text.trim()}
                  {low && (
                    <sup
                      aria-hidden
                      className="ml-0.5 font-semibold text-amber-700 dark:text-amber-300"
                    >
                      ?
                    </sup>
                  )}
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </Section>
  );
}
