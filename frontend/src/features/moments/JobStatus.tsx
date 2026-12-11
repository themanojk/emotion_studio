import { CircleAlertIcon, LoaderCircleIcon, RotateCcwIcon, SquareIcon } from "lucide-react";
import { toast } from "sonner";

import { type Run, useJobAction } from "@/api/hooks";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Progress } from "@/components/ui/progress";

import { elapsed, jobTimes, stagesOf, useNow } from "./jobTime";
import { JobSteps } from "./JobSteps";
import { runProgress } from "./progress";

type Props = { run: Run; sourceId: number };

/** Cancel (queued or running) or Try again (failed); viewers are refused by the server. */
function JobActions({ run, sourceId }: Props) {
  const act = useJobAction(sourceId);
  if (run.kind !== "find" && run.kind !== "build" && run.kind !== "split") return null;
  const action = run.status === "failed" ? "retry" : "cancel";
  return (
    <Button
      size="sm"
      variant="outline"
      disabled={act.isPending}
      onClick={() =>
        act.mutate(
          { runId: run.id, action },
          {
            onSuccess: () =>
              toast.success(action === "retry" ? "Started again" : `${NAME[run.kind]} cancelled`),
            onError: (e) => toast.error(e.message),
          },
        )
      }
    >
      {action === "retry" ? <RotateCcwIcon aria-hidden /> : <SquareIcon aria-hidden />}
      {action === "retry" ? "Try again" : "Cancel"}
    </Button>
  );
}

const NAME = {
  find: "Finding laughs",
  build: "Building clips",
  split: "Splitting by speaker",
  export: "Export",
  import: "Import",
};

/** What a queued or running job is doing, or why it failed. */
export function JobStatus({ run, sourceId }: Props) {
  const cancelled = run.error?.startsWith("cancelled");
  if (run.status === "failed")
    return (
      <Alert variant={cancelled ? "default" : "destructive"}>
        <CircleAlertIcon aria-hidden />
        <AlertTitle>
          {NAME[run.kind]} {cancelled ? "cancelled" : "failed"}
        </AlertTitle>
        <AlertDescription className="flex flex-wrap items-center justify-between gap-2">
          <span>{run.error ?? "No reason was recorded; see data/logs."}</span>
          <JobActions run={run} sourceId={sourceId} />
        </AlertDescription>
        {stagesOf(run).some((s) => s.started_at) && (
          <div className="col-start-2 mt-2">
            <JobSteps run={run} />
          </div>
        )}
      </Alert>
    );
  if (run.status === "queued")
    return (
      <Alert>
        <LoaderCircleIcon aria-hidden className="animate-spin" />
        <AlertTitle>{NAME[run.kind]}: waiting for the worker</AlertTitle>
        <AlertDescription>
          <p>
            It starts as soon as a worker is free. If nothing happens, check that one runs:{" "}
            <code className="rounded bg-muted px-1 text-xs">make worker</code> (or{" "}
            <code className="rounded bg-muted px-1 text-xs">make worker-service-status</code>). A
            job the worker never received is sent again by itself.
          </p>
          {stagesOf(run).length > 0 && (
            <div className="mt-3">
              <JobSteps run={run} />
            </div>
          )}
          <div className="mt-2">
            <JobActions run={run} sourceId={sourceId} />
          </div>
        </AlertDescription>
      </Alert>
    );
  return <Running run={run} sourceId={sourceId} />;
}

/** A running job: an overall bar with time spent and a rough time left, then every step. */
function Running({ run, sourceId }: Props) {
  const now = useNow(true);
  const { pct } = runProgress(run);
  const times = jobTimes(run, now);
  // time left from the pace so far; only once there is enough of it to go on
  const left =
    times && pct != null && pct >= 5 && pct < 100 ? (times.spent * (100 - pct)) / pct : null;
  return (
    <div role="status" className="space-y-3 rounded-lg border bg-card p-4">
      <div className="flex flex-wrap items-center justify-between gap-3 text-sm">
        <span className="flex items-center gap-2 font-medium">
          <LoaderCircleIcon aria-hidden className="size-4 animate-spin text-primary" />
          {NAME[run.kind]}
          {pct != null && <span className="tabular-nums text-muted-foreground">{pct}%</span>}
        </span>
        <span className="flex items-center gap-3 text-muted-foreground">
          {times && (
            <span className="tabular-nums">
              {elapsed(times.spent)} so far
              {left != null && ` · about ${elapsed(left)} left`}
            </span>
          )}
          <JobActions run={run} sourceId={sourceId} />
        </span>
      </div>
      {pct != null ? (
        <Progress value={pct} aria-label={`${NAME[run.kind]} progress`} />
      ) : (
        // no measure yet: a moving bar, so it doesn't look stuck at zero
        <div className="h-2 overflow-hidden rounded-full bg-primary/20" aria-hidden>
          <div className="h-full w-1/3 animate-pulse rounded-full bg-primary" />
        </div>
      )}
      {stagesOf(run).length > 0 && <JobSteps run={run} now={now} />}
    </div>
  );
}
