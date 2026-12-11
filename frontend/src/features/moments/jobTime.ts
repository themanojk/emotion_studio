import { useEffect, useState } from "react";

import type { Run } from "@/api/hooks";

export type Stage = NonNullable<Run["stages"]>[number];

/** A run's steps (older runs have none). */
export const stagesOf = (run: Run): Stage[] => run.stages ?? [];

/** "42 s", "3 min 05 s", "1 h 02 min" */
export function elapsed(seconds: number): string {
  const t = Math.max(0, Math.floor(seconds));
  if (t < 60) return `${t} s`;
  const h = Math.floor(t / 3600);
  const m = Math.floor((t % 3600) / 60);
  if (h > 0) return `${h} h ${String(m).padStart(2, "0")} min`;
  return `${m} min ${String(t % 60).padStart(2, "0")} s`;
}

export const secs = (a: string, b: number) => (b - Date.parse(a)) / 1000;

/** The current time, every second while `live` (for clocks that tick). */
export function useNow(live: boolean): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!live) return;
    const id = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(id);
  }, [live]);
  return now;
}

/** When the job started its first step, and how long it has been going (or went). */
export function jobTimes(run: Run, now: number) {
  const first = stagesOf(run).find((s) => s.started_at)?.started_at;
  if (!first) return null;
  const last = [...stagesOf(run)].reverse().find((s) => s.ended_at)?.ended_at;
  const end = run.status === "running" ? now : last ? Date.parse(last) : now;
  return { spent: secs(first, end) };
}

/** "14:05:09", the time of day in the viewer's zone */
export const clockTime = (iso: string) =>
  new Date(iso).toLocaleTimeString([], {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });

/** "11 Dec, 14:05" */
export const dayTime = (iso: string) =>
  new Date(iso).toLocaleString([], {
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });

/** What each kind of job is called. */
export const NAME = {
  analyse: "Analysing audio",
  find: "Finding laughs",
  build: "Building clips",
  split: "Splitting by speaker",
  export: "Export",
  import: "Import",
};

/** How long a run took, or has been going. */
export function runDuration(run: Run, now: number): string | null {
  const first =
    run.log?.[0]?.at ?? run.stages?.find((s) => s.started_at)?.started_at ?? run.started_at;
  if (run.status === "queued") return null;
  const end = run.finished_at ? Date.parse(run.finished_at) : now;
  return elapsed(secs(first, end));
}
