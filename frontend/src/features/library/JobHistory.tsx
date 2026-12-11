import { CheckCircle2Icon, CircleAlertIcon, LoaderCircleIcon, SquareIcon } from "lucide-react";

import { type Run, useRuns } from "@/api/hooks";
import { QueryState } from "@/components/QueryState";
import { Badge } from "@/components/ui/badge";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";
import { JobActions } from "@/features/moments/JobStatus";
import { JobSteps } from "@/features/moments/JobSteps";
import { NAME, clockTime, dayTime, runDuration, useNow } from "@/features/moments/jobTime";

/** How a run ended (or that it hasn't yet), in a word. */
export function RunBadge({ run }: { run: Run }) {
  if (run.status === "running")
    return (
      <Badge variant="secondary" className="gap-1">
        <LoaderCircleIcon aria-hidden className="size-3 animate-spin text-primary" /> Running
      </Badge>
    );
  if (run.status === "queued")
    return (
      <Badge variant="outline" className="gap-1">
        <LoaderCircleIcon aria-hidden className="size-3 animate-spin" /> Waiting
        {run.ahead != null && run.ahead > 0 && ` · ${run.ahead} ahead`}
      </Badge>
    );
  if (run.status === "done")
    return (
      <Badge variant="secondary" className="gap-1">
        <CheckCircle2Icon aria-hidden className="size-3 text-primary" /> Done
      </Badge>
    );
  const cancelled = run.error?.startsWith("cancelled");
  return (
    <Badge variant={cancelled ? "outline" : "destructive"} className="gap-1">
      {cancelled ? (
        <SquareIcon aria-hidden className="size-3" />
      ) : (
        <CircleAlertIcon aria-hidden className="size-3" />
      )}
      {cancelled ? "Cancelled" : "Failed"}
    </Badge>
  );
}

function RunEntry({ run, sourceId }: { run: Run; sourceId: number }) {
  const now = useNow(run.status === "running");
  const took = runDuration(run, now);
  return (
    <article
      className="space-y-3 rounded-lg border p-4"
      aria-label={`${NAME[run.kind]}, run ${run.id}`}
    >
      <header className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <span className="font-medium">{NAME[run.kind]}</span>
          <RunBadge run={run} />
          {run.where === "gpu" && <Badge variant="outline">Remote GPU</Badge>}
          {run.where === "cpu" && <Badge variant="outline">Remote CPU</Badge>}
        </div>
        <span className="text-xs tabular-nums text-muted-foreground">
          {dayTime(run.started_at)}
          {took && ` · ${run.finished_at ? "took" : "so far"} ${took}`}
        </span>
      </header>
      {run.error && !run.error.startsWith("cancelled") && (
        <p className="text-sm text-destructive">{run.error}</p>
      )}
      {(run.stages?.length ?? 0) > 0 &&
        (run.status === "queued" ||
        run.status === "running" ||
        run.stages?.some((s) => s.started_at) ? (
          <JobSteps run={run} now={now} clock />
        ) : (
          <p className="text-xs text-muted-foreground">
            This job ran before step times were recorded.
          </p>
        ))}
      {(run.log?.length ?? 0) > 0 && (
        <details open={run.status !== "done"}>
          <summary className="cursor-pointer text-xs font-medium text-muted-foreground">
            Log ({run.log?.length} lines)
          </summary>
          <ol
            aria-label="Log"
            className="mt-2 max-h-64 space-y-0.5 overflow-auto rounded bg-muted/40 p-2 font-mono text-xs"
          >
            {run.log?.map((line, i) => (
              <li key={i} className="flex gap-3">
                <time dateTime={line.at} className="shrink-0 text-muted-foreground tabular-nums">
                  {clockTime(line.at)}
                </time>
                <span className="min-w-0 break-words">{line.text}</span>
              </li>
            ))}
          </ol>
        </details>
      )}
      {run.status !== "done" && (
        <div>
          <JobActions run={run} sourceId={sourceId} />
        </div>
      )}
    </article>
  );
}

/** A recording's jobs, newest first: each step with when it started and how long it took, and a
 * timestamped log. Kept after the job ends. */
export function JobHistory({
  sourceId,
  onClose,
}: {
  sourceId: number | null;
  onClose: () => void;
}) {
  const { data, isPending, error } = useRuns(sourceId == null ? [] : [sourceId], 20);
  const item = data?.find((x) => x.source_id === sourceId);
  return (
    <Sheet open={sourceId != null} onOpenChange={(open) => !open && onClose()}>
      <SheetContent className="w-full overflow-y-auto sm:max-w-xl">
        <SheetHeader>
          <SheetTitle>Job history</SheetTitle>
          <SheetDescription className="break-words">{item?.file_name ?? " "}</SheetDescription>
        </SheetHeader>
        <div className="space-y-3 px-4 pb-6">
          <QueryState isPending={isPending} error={error}>
            {item && item.runs.length === 0 && (
              <p className="text-sm text-muted-foreground">
                No jobs have run on this recording yet.
              </p>
            )}
            {item?.runs.map((run) => (
              <RunEntry key={run.id} run={run} sourceId={item.source_id} />
            ))}
          </QueryState>
        </div>
      </SheetContent>
    </Sheet>
  );
}
