import { useState } from "react";

import { useClipEdit, type ClipDetail, type ReviewStatus } from "../../api/hooks";
import { SaveStatus } from "./SaveStatus";
import { Section } from "./Section";

type Props = { clip: ClipDetail; onReload: () => void };
type Split = ClipDetail["record"]["split"];

// rejection reasons named in collection rules section 2
const COMMON_REASONS = [
  "overlapping voices",
  "background laughter",
  "cut-off words",
  "unintelligible",
  "music",
];
const DECISIONS: { value: ReviewStatus; text: string }[] = [
  { value: "approved", text: "Approve" },
  { value: "needs_correction", text: "Needs correction" },
  { value: "rejected", text: "Reject" },
];
const SPLITS: Split[] = ["unassigned", "train", "validation", "test"];

/** The review decision, the split, and whether this is the second listener. */
export function DecisionSection({ clip, onReload }: Props) {
  const rv = clip.record.review;
  const [status, setStatus] = useState<ReviewStatus>(
    rv.status === "draft" ? "approved" : rv.status,
  );
  const [reasons, setReasons] = useState<string[]>(
    rv.rejection_reasons.filter((r) => COMMON_REASONS.includes(r)),
  );
  const [other, setOther] = useState(
    rv.rejection_reasons.filter((r) => !COMMON_REASONS.includes(r)).join("; "),
  );
  const [split, setSplit] = useState<Split>(clip.record.split);
  const [second, setSecond] = useState(Boolean(rv.reviewer) && !rv.second_reviewer);
  const save = useClipEdit("review", clip.id);

  const allReasons = [
    ...reasons,
    ...other
      .split(";")
      .map((r) => r.trim())
      .filter(Boolean),
  ];
  const needsReason = status === "rejected" && allReasons.length === 0;

  function toggle(r: string) {
    setReasons((all) => (all.includes(r) ? all.filter((x) => x !== r) : [...all, r]));
  }

  return (
    <Section title="Decision" id="decision-title">
      <p className="text-sm text-neutral-700">
        Now: {rv.status.replaceAll("_", " ")}
        {rv.reviewer ? `, first listener ${rv.reviewer}` : ""}
        {rv.second_reviewer ? `, second listener ${rv.second_reviewer}` : ""}
        {rv.reviewed_at ? ` (${new Date(rv.reviewed_at).toLocaleString()})` : ""}.
      </p>
      <fieldset className="flex flex-wrap gap-4 text-sm">
        <legend className="mb-1">Decision</legend>
        {DECISIONS.map((d) => (
          <label key={d.value} className="flex items-center gap-1">
            <input
              type="radio"
              name="decision"
              checked={status === d.value}
              onChange={() => setStatus(d.value)}
            />
            {d.text}
          </label>
        ))}
      </fieldset>
      {status !== "approved" && (
        <fieldset className="space-y-2 text-sm">
          <legend className="mb-1">
            Reasons{status === "rejected" ? " (at least one)" : " (optional)"}
          </legend>
          <div className="flex flex-wrap gap-4">
            {COMMON_REASONS.map((r) => (
              <label key={r} className="flex items-center gap-1">
                <input type="checkbox" checked={reasons.includes(r)} onChange={() => toggle(r)} />
                {r}
              </label>
            ))}
          </div>
          <label className="block">
            Other reasons (separate with ;)
            <input
              className="mt-1 block w-full rounded border border-neutral-300 px-2 py-1"
              value={other}
              onChange={(e) => setOther(e.target.value)}
            />
          </label>
        </fieldset>
      )}
      <div className="flex flex-wrap items-center gap-6 text-sm">
        <label>
          Split{" "}
          <select
            className="rounded border border-neutral-300 px-2 py-1"
            value={split}
            onChange={(e) => setSplit(e.target.value as Split)}
          >
            {SPLITS.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </select>
        </label>
        <label className="flex items-center gap-1">
          <input type="checkbox" checked={second} onChange={(e) => setSecond(e.target.checked)} />
          Record as second listener (needed for expressive spans; must be a different person)
        </label>
      </div>
      <div className="flex items-center gap-3">
        <button
          type="button"
          className="rounded bg-neutral-900 px-3 py-1.5 text-sm text-white disabled:opacity-50"
          disabled={save.isPending || needsReason}
          onClick={() =>
            save.mutate({
              revision: rv.revision,
              status,
              reasons: status === "approved" ? [] : allReasons,
              split,
              second,
            })
          }
        >
          Save decision
        </button>
        {needsReason && <span className="text-sm text-red-700">A rejection needs a reason.</span>}
        <SaveStatus error={save.error} isSuccess={save.isSuccess} onReload={onReload} />
      </div>
    </Section>
  );
}
