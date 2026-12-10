import type { ClipRecord } from "../../api/hooks";
import { Section } from "./Section";

type Props = {
  words: ClipRecord["transcript"]["words"];
  onSeek: (seconds: number) => void;
};

const LOW = 0.5;

/** The draft words with their automatic timings: click a word to hear it. */
export function WordsSection({ words, onSeek }: Props) {
  return (
    <Section title="Words (automatic alignment, unreviewed)" id="words-title">
      {words.length === 0 ? (
        <p className="text-sm text-neutral-600">No word timings.</p>
      ) : (
        <>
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
                    className={`rounded border px-2 py-0.5 text-sm hover:bg-neutral-100 ${
                      low
                        ? "border-dashed border-amber-500 bg-amber-50"
                        : "border-neutral-300 bg-white"
                    }`}
                  >
                    {w.text.trim()}
                    {low && (
                      <sup aria-hidden className="ml-0.5 text-amber-800">
                        ?
                      </sup>
                    )}
                  </button>
                </li>
              );
            })}
          </ul>
          <p className="text-xs text-neutral-600">
            Dashed with ? = the recogniser was less than {LOW * 100}% sure. Click a word to play
            from it.
          </p>
        </>
      )}
    </Section>
  );
}
