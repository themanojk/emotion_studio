import { useEffect, useState } from "react";

import { useClipEdit, type ClipDetail } from "@/api/hooks";
import { SaveButton } from "@/components/SaveButton";
import { Segmented } from "@/components/Segmented";

import { CHECKS, type Check, type CheckValue as Value, type QualityValues } from "./quality";
import { SaveStatus } from "./SaveStatus";
import { Section } from "./Section";

type Props = {
  clip: ClipDetail;
  onReload: () => void;
  /** The answers as they stand on screen, saved or not (for "Approve as heard"). */
  onDraft?: (values: QualityValues) => void;
};

type Choice = "unset" | "yes" | "no";

const toChoice = (v: Value): Choice => (v === null ? "unset" : v ? "yes" : "no");
const fromChoice = (c: Choice): Value => (c === "unset" ? null : c === "yes");

/** Listening checks: each is not checked (null), yes or no. A clipping number is not approval. */
export function QualitySection({ clip, onReload, onDraft }: Props) {
  const q = clip.record.quality;
  const [values, setValues] = useState<Record<Check, Value>>(
    () => Object.fromEntries(CHECKS.map(([k]) => [k, q[k] ?? null])) as Record<Check, Value>,
  );
  const save = useClipEdit("quality", clip.id);
  useEffect(() => onDraft?.(values), [values, onDraft]);
  const passed = CHECKS.filter(([k]) => values[k] === true).length;

  return (
    <Section
      title="Quality"
      id="quality-title"
      description={
        <>
          Measured: peak {q.peak_dbfs == null ? "?" : `${q.peak_dbfs.toFixed(1)} dBFS`}, clipped
          samples{" "}
          {q.clipped_sample_fraction == null
            ? "?"
            : `${(q.clipped_sample_fraction * 100).toFixed(2)}%`}
          {q.short_under_two_seconds ? ", shorter than 2 s" : ""}.
        </>
      }
      actions={
        <span className="text-xs text-muted-foreground tabular-nums">
          {passed}/{CHECKS.length} passed
        </span>
      }
    >
      <ul className="divide-y">
        {CHECKS.map(([key, text]) => (
          <li key={key} className="flex items-center justify-between gap-3 py-2 first:pt-0">
            <span className="text-sm">{text}</span>
            <Segmented
              label={text}
              value={toChoice(values[key])}
              onChange={(c) => setValues((v) => ({ ...v, [key]: fromChoice(c) }))}
              options={[
                {
                  value: "unset",
                  label: (
                    <>
                      <span aria-hidden>–</span>
                      <span className="sr-only">Not checked</span>
                    </>
                  ),
                  className: "w-8 data-[state=on]:bg-muted data-[state=on]:text-foreground",
                },
                {
                  value: "yes",
                  label: "Yes",
                  className: "data-[state=on]:bg-success data-[state=on]:text-white",
                },
                {
                  value: "no",
                  label: "No",
                  className: "data-[state=on]:bg-destructive data-[state=on]:text-white",
                },
              ]}
            />
          </li>
        ))}
      </ul>
      <div className="flex flex-wrap items-center gap-3">
        <SaveButton
          saving={save.isPending}
          onClick={() => save.mutate({ revision: clip.record.review.revision, ...values })}
        >
          Save quality checks
        </SaveButton>
        <SaveStatus
          what="Quality checks"
          error={save.error}
          isSuccess={save.isSuccess}
          submittedAt={save.submittedAt}
          onReload={onReload}
        />
      </div>
    </Section>
  );
}
