import { useState } from "react";

import { useClipEdit, type ClipDetail } from "../../api/hooks";
import { SaveStatus } from "./SaveStatus";
import { Section } from "./Section";

type Props = { clip: ClipDetail; onReload: () => void };

const CHECKS = [
  ["intelligible", "Every word is intelligible"],
  ["complete_words", "No cut-off words at the edges"],
  ["single_speaker", "Only one person speaks"],
  ["own_laugh", "The laughter is the speaker's own"],
  ["no_background_or_music", "No background laughter, voices or music"],
  ["no_audible_artifacts", "No audible compression or editing artifacts"],
  ["transcript_correct", "The verbatim transcript matches the audio"],
  ["channel_mix_reviewed", "Both channels checked before the mono mix"],
] as const;
type Check = (typeof CHECKS)[number][0];
type Value = boolean | null;

/** Listening checks: each is not checked (null), yes or no. A clipping number is not approval. */
export function QualitySection({ clip, onReload }: Props) {
  const q = clip.record.quality;
  const [values, setValues] = useState<Record<Check, Value>>(
    () => Object.fromEntries(CHECKS.map(([k]) => [k, q[k] ?? null])) as Record<Check, Value>,
  );
  const save = useClipEdit("quality", clip.id);
  const options: { value: Value; text: string }[] = [
    { value: null, text: "Not checked" },
    { value: true, text: "Yes" },
    { value: false, text: "No" },
  ];

  return (
    <Section title="Quality" id="quality-title">
      <p className="text-sm text-neutral-700">
        Measured: peak {q.peak_dbfs == null ? "?" : `${q.peak_dbfs.toFixed(1)} dBFS`}, clipped
        samples{" "}
        {q.clipped_sample_fraction == null
          ? "?"
          : `${(q.clipped_sample_fraction * 100).toFixed(2)}%`}
        {q.short_under_two_seconds ? ", shorter than 2 s" : ""}.
      </p>
      <div className="space-y-2">
        {CHECKS.map(([key, text]) => (
          <fieldset key={key} className="flex flex-wrap items-center gap-3 text-sm">
            <legend className="w-80 float-left">{text}</legend>
            {options.map((o) => (
              <label key={String(o.value)} className="flex items-center gap-1">
                <input
                  type="radio"
                  name={`quality-${key}`}
                  checked={values[key] === o.value}
                  onChange={() => setValues((v) => ({ ...v, [key]: o.value }))}
                />
                {o.text}
              </label>
            ))}
          </fieldset>
        ))}
      </div>
      <div className="flex items-center gap-3">
        <button
          type="button"
          className="rounded bg-neutral-900 px-3 py-1.5 text-sm text-white disabled:opacity-50"
          disabled={save.isPending}
          onClick={() => save.mutate({ revision: clip.record.review.revision, ...values })}
        >
          Save quality checks
        </button>
        <SaveStatus error={save.error} isSuccess={save.isSuccess} onReload={onReload} />
      </div>
    </Section>
  );
}
