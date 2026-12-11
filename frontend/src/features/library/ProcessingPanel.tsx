import { HistoryIcon, ListChecksIcon } from "lucide-react";

import { type Run, useRuns } from "@/api/hooks";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Progress } from "@/components/ui/progress";
import { JobActions } from "@/features/moments/JobStatus";
import { NAME, runDuration, useNow } from "@/features/moments/jobTime";
import { runProgress } from "@/features/moments/progress";

import { RunBadge } from "./JobHistory";

const ORDER = { running: 0, queued: 1, failed: 2, done: 3 } as const;

/** One line per recording: its latest job, where it is in line or how far it got, and how long. */
function Row({
  name,
  sourceId,
  run,
  onHistory,
}: {
  name: string;
  sourceId: number;
  run: Run | undefined;
  onHistory: () => void;
}) {
  const now = useNow(run?.status === "running");
  const { pct, text } = run ? runProgress(run) : { pct: null, text: null };
  const current =
    run?.status === "running"
      ? (run.stages?.findLast((s) => s.started_at && !s.ended_at)?.label ?? text)
      : null;
  const took = run ? runDuration(run, now) : null;
  return (
    <li className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-4 gap-y-1 px-4 py-3 sm:grid-cols-[minmax(0,2fr)_minmax(0,3fr)_auto]">
      <span className="truncate text-sm font-medium" title={name}>
        {name}
      </span>
      <div className="col-span-2 min-w-0 space-y-1 sm:col-span-1">
        {run ? (
          <>
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <span className="text-muted-foreground">
                {NAME[run.kind]}
                {run.where === "gpu" && " · Remote GPU"}
                {run.where === "cpu" && " · Remote CPU"}
              </span>
              <RunBadge run={run} />
              {current && <span className="truncate text-muted-foreground">{current}</span>}
              {took && (
                <span className="ml-auto tabular-nums text-muted-foreground">
                  {run.finished_at ? took : `${took} so far`}
                </span>
              )}
            </div>
            {run.status === "running" && pct != null && (
              <Progress value={pct} aria-label={`${name} progress`} />
            )}
            {run.status === "failed" && run.error && !run.error.startsWith("cancelled") && (
              <p className="truncate text-xs text-destructive" title={run.error}>
                {run.error}
              </p>
            )}
          </>
        ) : (
          <span className="text-xs text-muted-foreground">No jobs yet</span>
        )}
      </div>
      <div className="row-start-1 flex items-center gap-1 sm:row-auto">
        {run && run.status !== "done" && <JobActions run={run} sourceId={sourceId} />}
        <Button size="sm" variant="ghost" onClick={onHistory} aria-label={`Job history of ${name}`}>
          <HistoryIcon aria-hidden /> Log
        </Button>
      </div>
    </li>
  );
}

/** The recordings being processed or picked, in one place: running first, then waiting, then
 * the rest, each with its latest job. */
export function ProcessingPanel({
  sourceIds,
  onHistory,
  onClear,
}: {
  sourceIds: number[];
  onHistory: (sourceId: number) => void;
  /** forget the finished recordings sent together */
  onClear?: () => void;
}) {
  const { data } = useRuns(sourceIds, 1);
  if (sourceIds.length === 0 || !data) return null;
  const items = [...data].sort((a, b) => {
    const sa = a.runs[0] ? ORDER[a.runs[0].status] : 4;
    const sb = b.runs[0] ? ORDER[b.runs[0].status] : 4;
    return sa - sb || (a.runs[0]?.ahead ?? 0) - (b.runs[0]?.ahead ?? 0);
  });
  const count = (st: Run["status"]) => items.filter((x) => x.runs[0]?.status === st).length;
  const [running, waiting, failed] = [count("running"), count("queued"), count("failed")];
  return (
    <Card className="gap-0 py-0" aria-labelledby="processing-title">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 border-b px-4 py-3">
        <h2 id="processing-title" className="flex items-center gap-2 font-medium">
          <ListChecksIcon aria-hidden className="size-4" /> Processing
        </h2>
        <span className="text-sm text-muted-foreground">
          {items.length} recording{items.length === 1 ? "" : "s"}
          {running > 0 && ` · ${running} running`}
          {waiting > 0 && ` · ${waiting} waiting`}
          {failed > 0 && ` · ${failed} failed`}
        </span>
        {onClear && (
          <Button size="sm" variant="ghost" className="ml-auto" onClick={onClear}>
            Clear finished
          </Button>
        )}
      </div>
      <ul aria-label="Processing" className="max-h-96 divide-y overflow-auto">
        {items.map((x) => (
          <Row
            key={x.source_id}
            name={x.file_name}
            sourceId={x.source_id}
            run={x.runs[0]}
            onHistory={() => onHistory(x.source_id)}
          />
        ))}
      </ul>
    </Card>
  );
}
