import { useState } from "react";

import { useClipEdit, type ClipDetail, type ReviewStatus } from "@/api/hooks";
import { SaveButton } from "@/components/SaveButton";
import { Segmented } from "@/components/Segmented";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NativeSelect, NativeSelectOption } from "@/components/ui/native-select";

import { SaveStatus } from "./SaveStatus";
import { Section } from "./Section";

type Props = { clip: ClipDetail; onReload: () => void };
type Split = ClipDetail["record"]["split"];
type Decision = Exclude<ReviewStatus, "draft">;

// rejection reasons named in collection rules section 2
const COMMON_REASONS = [
  "overlapping voices",
  "background laughter",
  "cut-off words",
  "unintelligible",
  "music",
];
const SPLITS: Split[] = ["unassigned", "train", "validation", "test"];

/** The review decision, the split, and whether this is the second listener. */
export function DecisionSection({ clip, onReload }: Props) {
  const rv = clip.record.review;
  // a draft has no decision yet: nothing is preselected, so nothing looks approved before it is
  const [status, setStatus] = useState<Decision | null>(rv.status === "draft" ? null : rv.status);
  const [reasons, setReasons] = useState<string[]>(
    rv.rejection_reasons.filter((r) => COMMON_REASONS.includes(r)),
  );
  const [other, setOther] = useState(
    rv.rejection_reasons.filter((r) => !COMMON_REASONS.includes(r)).join("; "),
  );
  const [split, setSplit] = useState<Split>(clip.record.split);
  const [second, setSecond] = useState(Boolean(rv.reviewer) && !rv.second_reviewer);
  const save = useClipEdit("review", clip.id);
  const id = (name: string) => `decision-${name}-${clip.id}`;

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
    <Section
      title="Decision"
      id="decision-title"
      description={
        <>
          Now {rv.status.replaceAll("_", " ")}
          {rv.reviewer ? `, first listener ${rv.reviewer}` : ""}
          {rv.second_reviewer ? `, second listener ${rv.second_reviewer}` : ""}
          {rv.reviewed_at ? ` (${new Date(rv.reviewed_at).toLocaleString()})` : ""}.
        </>
      }
    >
      <Segmented
        label="Decision"
        className="grid w-full grid-cols-3 [&>*]:min-w-0"
        value={status}
        onChange={setStatus}
        options={[
          {
            value: "approved",
            label: "Approve",
            className: "data-[state=on]:bg-success data-[state=on]:text-white",
          },
          {
            value: "needs_correction",
            label: "Needs correction",
            className: "data-[state=on]:bg-warning data-[state=on]:text-black",
          },
          {
            value: "rejected",
            label: "Reject",
            className: "data-[state=on]:bg-destructive data-[state=on]:text-white",
          },
        ]}
      />
      {status === null && (
        <p className="text-sm text-muted-foreground">
          Not decided yet. Choose one, then <strong>Save decision</strong>: until then the clip
          stays a draft in the queue.
        </p>
      )}
      {(status === "needs_correction" || status === "rejected") && (
        <fieldset className="space-y-3 rounded-lg border bg-muted/30 p-3">
          <legend className="px-1 text-sm font-medium">
            Reasons{status === "rejected" ? " (at least one)" : " (optional)"}
          </legend>
          <div className="flex flex-wrap gap-x-4 gap-y-2">
            {COMMON_REASONS.map((r) => (
              <Label key={r} className="font-normal">
                <Checkbox checked={reasons.includes(r)} onCheckedChange={() => toggle(r)} />
                {r}
              </Label>
            ))}
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor={id("other")}>Other reasons (separate with ;)</Label>
            <Input id={id("other")} value={other} onChange={(e) => setOther(e.target.value)} />
          </div>
        </fieldset>
      )}
      <div className="grid gap-3">
        <div className="flex items-center gap-3">
          <Label htmlFor={id("split")}>Split</Label>
          <NativeSelect
            id={id("split")}
            size="sm"
            value={split}
            onChange={(e) => setSplit(e.target.value as Split)}
          >
            {SPLITS.map((s) => (
              <NativeSelectOption key={s} value={s}>
                {s}
              </NativeSelectOption>
            ))}
          </NativeSelect>
        </div>
        <Label className="items-start font-normal leading-snug">
          <Checkbox
            className="mt-0.5"
            checked={second}
            onCheckedChange={(v) => setSecond(v === true)}
          />
          <span>
            Record as second listener
            <span className="block text-xs text-muted-foreground">
              Needed for expressive spans; must be a different person.
            </span>
          </span>
        </Label>
      </div>
      <div className="flex flex-wrap items-center gap-3">
        <SaveButton
          saving={save.isPending}
          disabled={needsReason || status === null}
          onClick={() =>
            status &&
            save.mutate({
              revision: rv.revision,
              status,
              reasons: status === "approved" ? [] : allReasons,
              split,
              second,
            })
          }
        >
          {status === "rejected"
            ? "Save rejection"
            : status === "approved"
              ? "Save approval"
              : "Save decision"}
        </SaveButton>
        {needsReason && (
          <span className="text-sm text-destructive">A rejection needs a reason.</span>
        )}
        <SaveStatus
          what="Decision"
          error={save.error}
          isSuccess={save.isSuccess}
          submittedAt={save.submittedAt}
          onReload={onReload}
        />
      </div>
    </Section>
  );
}
