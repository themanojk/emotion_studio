import { CircleAlertIcon, LoaderCircleIcon } from "lucide-react";

import type { Run } from "@/api/hooks";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Progress } from "@/components/ui/progress";

import { runProgress } from "./progress";

type Props = { run: Run };

const NAME = {
  find: "Finding laughs",
  build: "Building clips",
  split: "Splitting by speaker",
  export: "Export",
  import: "Import",
};

/** What a queued or running job is doing, or why it failed. */
export function JobStatus({ run }: Props) {
  if (run.status === "failed")
    return (
      <Alert variant="destructive">
        <CircleAlertIcon aria-hidden />
        <AlertTitle>{NAME[run.kind]} failed</AlertTitle>
        <AlertDescription>{run.error ?? "No reason was recorded; see data/logs."}</AlertDescription>
      </Alert>
    );
  if (run.status === "queued")
    return (
      <Alert>
        <LoaderCircleIcon aria-hidden className="animate-spin" />
        <AlertTitle>{NAME[run.kind]}: waiting for the worker</AlertTitle>
        <AlertDescription>
          <p>
            It starts as soon as a worker is running. If nothing happens, start one in a terminal:
          </p>
          <code className="mt-1 block rounded bg-muted px-2 py-1 text-xs">
            cd backend && uv run dramatiq emotion_clips.worker.tasks --processes 1 --threads 1
          </code>
        </AlertDescription>
      </Alert>
    );
  const { pct, text } = runProgress(run);
  return (
    <div role="status" className="space-y-2 rounded-lg border bg-card p-4">
      <div className="flex items-center justify-between gap-3 text-sm">
        <span className="flex items-center gap-2 font-medium">
          <LoaderCircleIcon aria-hidden className="size-4 animate-spin text-primary" />
          {NAME[run.kind]}
        </span>
        <span className="text-muted-foreground">
          {text}
          {pct != null && ` · ${pct}%`}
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
    </div>
  );
}
