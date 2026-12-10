import { CheckCheckIcon, CircleAlertIcon, UserCheckIcon } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";

import { useClipEdit, useUsers, type ClipDetail } from "@/api/hooks";
import { LabelSwatch } from "@/components/LabelSwatch";
import { SaveButton } from "@/components/SaveButton";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Kbd } from "@/components/ui/kbd";
import { Label } from "@/components/ui/label";
import { NativeSelect, NativeSelectOption } from "@/components/ui/native-select";
import { useReviewer } from "@/lib/useReviewer";

import { isTyping } from "@/lib/isTyping";
import { CHECKS, type QualityValues } from "./quality";
import { SaveStatus } from "./SaveStatus";
import { Section } from "./Section";
import { labelInfo, round3, spansForApproval, toBody, type DraftSpan } from "./spans";

type Split = "train" | "validation" | "test";

type Props = {
  clip: ClipDetail;
  spans: DraftSpan[];
  text: string;
  languages: string[];
  quality: QualityValues | null;
  onReload: () => void;
  /** Called after a save, to move on to the next clip. */
  onDone: () => void;
  onReject: () => void;
};

/** The fast path: what "Approve as heard" will save, and one key (A) to save it and move on.
 * Everything listed is what is on screen now; the listener confirms it by approving. */
export function QuickReviewCard(props: Props) {
  const { clip, text, languages, quality, onReload, onDone, onReject } = props;
  const rec = clip.record;
  const rv = rec.review;
  const chosen = useReviewer();
  const { data: users } = useUsers();
  // no handle chosen means the tenant's owner
  const handle = chosen ?? users?.find((u) => u.role === "owner")?.handle ?? null;
  const approve = useClipEdit("approve", clip.id);
  const second = useClipEdit("review", clip.id);
  const [split, setSplit] = useState<Split>(
    rec.split === "unassigned" ? "train" : (rec.split as Split),
  );

  const spans = spansForApproval(props.spans, rec.audio.duration_seconds);
  const expressive = spans.some((s) => s.label && s.label !== "neutral");
  const speaker =
    clip.speakers.find((s) => s.key === rec.speaker.speaker_id) ?? clip.proposed_speaker;
  const failed = CHECKS.filter(([k]) => quality?.[k] === false).map(([, text]) => text);
  const unlabelled = spans.some((s) => !s.label);

  // approved with the first listener's part unfinished (spans, text, speaker or a check missing)
  const unfinished =
    rv.status === "approved" &&
    (rec.delivery.reviewed_spans.length === 0 ||
      rec.speaker.assignment_status !== "confirmed" ||
      rec.transcript.verbatim_text == null ||
      CHECKS.some(([k]) => k !== "own_laugh" && rec.quality[k] == null));
  const isDraft = rv.status === "draft" || rv.status === "needs_correction" || unfinished;
  const firstListener = rv.reviewer;
  const needsSecond =
    !unfinished &&
    rv.status === "approved" &&
    !rv.second_reviewer &&
    rec.delivery.reviewed_spans.some((s) => s.label !== "neutral");
  const samePerson = handle != null && handle === firstListener;

  const blocked = !speaker
    ? "No speaker proposed: choose one in Speaker first."
    : !text.trim()
      ? "The transcript is empty."
      : languages.length === 0
        ? "Tick at least one language in Transcript."
        : unlabelled
          ? "A span has no label yet."
          : failed.length > 0
            ? `A quality check is “No” (${failed[0]}): reject this clip instead.`
            : null;

  function runApprove() {
    if (blocked || !speaker) return;
    const checks = Object.fromEntries(
      CHECKS.filter(([k]) => k !== "own_laugh" || expressive).map(([k]) => [k, true]),
    );
    approve.mutate(
      {
        revision: rv.revision,
        spans: toBody(spans),
        verbatim: text,
        languages: languages.filter((l): l is "hi" | "en" => l === "hi" || l === "en"),
        speaker_id: speaker.id,
        split,
        quality: checks,
      },
      {
        onSuccess: () => {
          toast.success(`Clip ${rec.display_number} approved`);
          onDone();
        },
      },
    );
  }

  function runSecond() {
    second.mutate(
      {
        revision: rv.revision,
        status: "approved",
        second: true,
        reasons: [],
        split: rec.split === "unassigned" ? split : undefined,
      },
      {
        onSuccess: () => {
          toast.success(`Clip ${rec.display_number} confirmed by a second listener`);
          onDone();
        },
      },
    );
  }

  // A approves (or confirms as second listener) and moves on
  const action = useRef<(() => void) | null>(null);
  useEffect(() => {
    action.current =
      isDraft && !blocked ? runApprove : needsSecond && !samePerson ? runSecond : null;
  });
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (isTyping(e.target) || e.metaKey || e.ctrlKey || e.altKey) return;
      if ((e.key === "a" || e.key === "A") && action.current) {
        e.preventDefault();
        action.current();
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  if (needsSecond)
    return (
      <Section
        title="Second listener"
        id="quick-title"
        className="ring-primary/30"
        description={`Approved by ${firstListener ?? "the first listener"}. Expressive clips need a second, different listener.`}
      >
        {samePerson ? (
          <p className="text-sm text-muted-foreground">
            You were the first listener. Switch “Reviewing as” (top right) to someone else to
            confirm it.
          </p>
        ) : (
          <div className="flex flex-wrap items-center gap-3">
            <SaveButton saving={second.isPending} onClick={runSecond} aria-keyshortcuts="A">
              <UserCheckIcon aria-hidden /> Confirm as second listener <Kbd>A</Kbd>
            </SaveButton>
            <Button variant="outline" onClick={onReject}>
              Disagree…
            </Button>
          </div>
        )}
        <SaveStatus
          what="Second listen"
          error={second.error}
          isSuccess={false}
          submittedAt={second.submittedAt}
          onReload={onReload}
        />
      </Section>
    );

  if (!isDraft)
    return (
      <Section title="Quick review" id="quick-title" description="This clip has a decision.">
        <p className="text-sm text-muted-foreground">
          {rv.status === "approved" ? "Approved" : "Rejected"}
          {firstListener ? ` by ${firstListener}` : ""}
          {rv.second_reviewer ? `, second listener ${rv.second_reviewer}` : ""}. Change it in
          Decision below if needed.
        </p>
      </Section>
    );

  return (
    <Section
      title="Quick review"
      id="quick-title"
      className="ring-primary/30"
      description={
        unfinished
          ? "Approved, but part of the review was never saved. Listen; if all of this is right, approve it as heard to save the rest in one step."
          : "Listen; if this is right, approve it in one step. Fix anything first in the cards below."
      }
    >
      <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1.5 text-sm">
        <dt className="text-muted-foreground">Spans</dt>
        <dd className="space-y-0.5">
          {props.spans.length === 0 && (
            <span className="text-muted-foreground">No laughter marked: </span>
          )}
          {spans.map((s) => (
            <span key={s.key} className="flex items-center gap-1.5">
              <LabelSwatch label={s.label} />
              {labelInfo(s.label)?.name ?? "needs a label"}
              <span className="font-mono text-xs text-muted-foreground">
                {round3(s.start_s).toFixed(2)}–{round3(s.end_s).toFixed(2)} s
              </span>
            </span>
          ))}
        </dd>
        <dt className="text-muted-foreground">Text</dt>
        <dd className="line-clamp-2" lang="hi" title={text}>
          {text || "—"}
        </dd>
        <dt className="text-muted-foreground">Speaker</dt>
        <dd>{speaker?.key ?? "—"}</dd>
        <dt className="text-muted-foreground">Checks</dt>
        <dd>
          {failed.length > 0 ? (
            <Badge variant="destructive">{failed.length} marked “No”</Badge>
          ) : (
            "all pass, as you approve"
          )}
        </dd>
      </dl>
      <div className="flex items-center gap-2">
        <Label htmlFor={`quick-split-${clip.id}`} className="text-muted-foreground">
          Split
        </Label>
        <NativeSelect
          id={`quick-split-${clip.id}`}
          size="sm"
          value={split}
          onChange={(e) => setSplit(e.target.value as Split)}
        >
          <NativeSelectOption value="train">train</NativeSelectOption>
          <NativeSelectOption value="validation">validation</NativeSelectOption>
          <NativeSelectOption value="test">test</NativeSelectOption>
        </NativeSelect>
      </div>
      {blocked && (
        <p className="flex items-center gap-1.5 text-sm text-amber-700 dark:text-amber-300">
          <CircleAlertIcon aria-hidden className="size-4" /> {blocked}
        </p>
      )}
      <div className="flex flex-wrap items-center gap-2">
        <SaveButton
          saving={approve.isPending}
          disabled={blocked != null}
          onClick={runApprove}
          aria-keyshortcuts="A"
        >
          <CheckCheckIcon aria-hidden /> Approve as heard <Kbd>A</Kbd>
        </SaveButton>
        <Button variant="outline" onClick={onReject}>
          Reject…
        </Button>
      </div>
      <SaveStatus
        what="Approval"
        error={approve.error}
        isSuccess={false}
        submittedAt={approve.submittedAt}
        onReload={onReload}
      />
      {expressive && (
        <p className="text-xs text-muted-foreground">
          Laughter or smiling needs a second listener afterwards: they find it under “Second
          listener” in the queue.
        </p>
      )}
    </Section>
  );
}
