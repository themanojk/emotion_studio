import { CheckIcon, CircleIcon, LoaderCircleIcon, MinusIcon, XIcon } from "lucide-react";

import type { Run } from "@/api/hooks";
import { cn } from "@/lib/utils";

import { clockTime, elapsed, secs, stagesOf } from "./jobTime";

/** Every step of a job, in order: done (with its time), the current one (time ticking, what it
 * is doing now), the ones still to come, and any it did not need. */
export function JobSteps({
  run,
  now = 0,
  clock = false,
}: {
  run: Run;
  now?: number;
  /** also show the time of day each step started */
  clock?: boolean;
}) {
  const stages = stagesOf(run);
  const running = run.status === "running";
  const current = running
    ? stages.findLastIndex((s) => s.started_at && !s.ended_at)
    : run.status === "failed"
      ? stages.findLastIndex((s) => s.started_at)
      : -1;
  return (
    <ol aria-label="Steps" className="space-y-1.5 text-sm">
      {stages.map((s, i) => {
        const state = s.skipped
          ? "skipped"
          : i === current
            ? running
              ? "running"
              : "stopped"
            : s.ended_at
              ? "done"
              : "waiting";
        const time =
          s.started_at && (s.ended_at || state === "running")
            ? elapsed(secs(s.started_at, s.ended_at ? Date.parse(s.ended_at) : now))
            : null;
        return (
          <li key={s.key} data-state={state} className="flex items-start gap-2.5">
            <span className="mt-0.5 flex size-4 shrink-0 items-center justify-center">
              {state === "done" && <CheckIcon aria-hidden className="size-4 text-primary" />}
              {state === "running" && (
                <LoaderCircleIcon aria-hidden className="size-4 animate-spin text-primary" />
              )}
              {state === "stopped" && <XIcon aria-hidden className="size-4 text-destructive" />}
              {state === "waiting" && (
                <CircleIcon aria-hidden className="size-3 text-muted-foreground/50" />
              )}
              {state === "skipped" && (
                <MinusIcon aria-hidden className="size-3.5 text-muted-foreground/50" />
              )}
            </span>
            <span className="min-w-0 flex-1">
              <span
                className={cn(
                  state === "running" && "font-medium",
                  (state === "waiting" || state === "skipped") && "text-muted-foreground",
                )}
              >
                {s.label}
                {state === "skipped" && " · not needed"}
              </span>
              {state === "running" && run.step && (
                <span className="block truncate text-xs text-muted-foreground">
                  {/* "transcribing and cutting: 340 of 1220 stretches" -> "340 of 1220 stretches" */}
                  {run.step.includes(": ") ? run.step.slice(run.step.indexOf(": ") + 2) : run.step}
                </span>
              )}
            </span>
            <span className="shrink-0 text-xs tabular-nums text-muted-foreground">
              {clock && s.started_at && (
                <time dateTime={s.started_at} className="mr-2">
                  {clockTime(s.started_at)}
                </time>
              )}
              {time ?? (state === "waiting" ? "—" : "")}
            </span>
          </li>
        );
      })}
    </ol>
  );
}
