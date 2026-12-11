import {
  CheckCircle2Icon,
  CircleAlertIcon,
  CircleDashedIcon,
  LoaderCircleIcon,
} from "lucide-react";

import type { Source } from "@/api/hooks";
import { Badge } from "@/components/ui/badge";
import { Progress } from "@/components/ui/progress";

type Status = NonNullable<Source["progress"]>;

const JOB = {
  analyse: "Analysing audio",
  find: "Finding laughs",
  build: "Building clips",
  split: "Splitting by speaker",
};
const DID = {
  analyse: "analysed",
  find: "laughs found",
  build: "clips built",
  split: "split by speaker",
};

const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

/** Is the recording processed? Its latest job (running, waiting, failed) or what it has given. */
export function ProcessingCell({ progress }: { progress?: Status | null }) {
  if (
    progress?.analysed &&
    progress.moments === 0 &&
    progress.clips === 0 &&
    progress.state !== "running" &&
    progress.state !== "queued" &&
    progress.state !== "failed"
  )
    return (
      <Badge variant="secondary" className="gap-1">
        <CheckCircle2Icon aria-hidden className="size-3 text-primary" /> Analysed
      </Badge>
    );
  if (!progress || progress.state === "new")
    return (
      <Badge variant="outline" className="gap-1 text-muted-foreground">
        <CircleDashedIcon aria-hidden className="size-3" /> Not processed
      </Badge>
    );
  const job = progress.job ? JOB[progress.job] : "Job";
  if (progress.state === "running")
    return (
      <div className="w-40 space-y-1" title={progress.step ?? undefined}>
        <span className="flex items-center gap-1.5 text-sm font-medium">
          <LoaderCircleIcon aria-hidden className="size-3.5 animate-spin text-primary" />
          {job}
          {progress.pct != null && (
            <span className="tabular-nums text-muted-foreground">{progress.pct}%</span>
          )}
        </span>
        {progress.pct != null && <Progress value={progress.pct} aria-label={`${job} progress`} />}
      </div>
    );
  if (progress.state === "queued")
    return (
      <Badge variant="secondary" className="gap-1">
        <LoaderCircleIcon aria-hidden className="size-3 animate-spin" /> {job}: waiting
      </Badge>
    );
  const made = [
    progress.moments > 0 && plural(progress.moments, "moment"),
    progress.unanswered > 0 && `${progress.unanswered} to answer`,
    progress.clips > 0 && plural(progress.clips, "clip"),
  ].filter(Boolean);
  const cancelled = progress.error?.startsWith("cancelled");
  const done = progress.done ?? [];
  // a failed or cancelled job on a recording that was processed before: it is still processed
  const earlier = done.length > 0 || progress.clips > 0 || progress.moments > 0;
  const failed = progress.state === "failed";
  return (
    <div className="space-y-0.5">
      {failed && !earlier ? (
        <Badge
          variant={cancelled ? "outline" : "destructive"}
          className="gap-1"
          title={progress.error ?? undefined}
        >
          <CircleAlertIcon aria-hidden className="size-3" />
          {job} {cancelled ? "cancelled" : "failed"}
        </Badge>
      ) : (
        <Badge variant="secondary" className="gap-1">
          <CheckCircle2Icon aria-hidden className="size-3 text-primary" /> Processed
        </Badge>
      )}
      {made.length > 0 && (
        <p
          className="text-xs text-muted-foreground"
          title={done.length > 0 ? `Done: ${done.map((d) => DID[d]).join(", ")}` : undefined}
        >
          {made.join(" · ")}
        </p>
      )}
      {failed && earlier && (
        <p
          className={`text-xs ${cancelled ? "text-muted-foreground" : "text-destructive"}`}
          title={progress.error ?? undefined}
        >
          Last{" "}
          {progress.job === "find"
            ? "scan"
            : progress.job === "split"
              ? "split"
              : progress.job === "analyse"
                ? "analysis"
                : "build"}{" "}
          {cancelled ? "cancelled" : "failed"}
        </p>
      )}
    </div>
  );
}
