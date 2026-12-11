import {
  CheckIcon,
  CircleDashedIcon,
  CpuIcon,
  LoaderCircleIcon,
  MicrochipIcon,
  XIcon,
} from "lucide-react";

import { type Machine, useMachines } from "@/api/hooks";
import { Badge } from "@/components/ui/badge";
import { Card } from "@/components/ui/card";
import { clockTime, elapsed, secs, useNow } from "@/features/moments/jobTime";
import { cn } from "@/lib/utils";

type Item = Machine["items"][number];

const PHASE: Record<string, string> = {
  starting: "Getting a machine",
  installing: "Installing the software",
  working: "Working",
  idle: "Nothing to do",
  stopping: "Stopping",
  stopped: "Stopped and removed",
  failed: "Failed",
};

/** The shared machines that work through the Library's remote jobs in turn: what each is doing
 * now, how it was set up, and its queue with each recording's state. */
export function MachinesPanel() {
  const { data } = useMachines();
  const live = (data ?? []).some((m) => !["stopped", "failed"].includes(m.phase));
  const now = useNow(live);
  if (!data || data.length === 0) return null;
  return (
    <section aria-label="Shared machines" className="space-y-2">
      <h2 className="text-sm font-semibold">Shared machines</h2>
      <div className="grid gap-3 lg:grid-cols-2">
        {data.map((m) => (
          <MachineCard key={m.id} m={m} now={now} />
        ))}
      </div>
    </section>
  );
}

function MachineCard({ m, now }: { m: Machine; now: number }) {
  const ended = m.phase === "stopped" || m.phase === "failed";
  const rented = m.requested_at
    ? (m.ended_at ? Date.parse(m.ended_at) : now) - Date.parse(m.requested_at)
    : 0;
  const cost = m.hourly_usd ? (rented / 3_600_000) * m.hourly_usd : 0;
  const Icon = m.stage === "gpu" ? MicrochipIcon : CpuIcon;
  const working = m.items.filter((i) => i.state === "working");
  const setupEnd = m.ready_at ?? m.setup.at(-1)?.ended_at ?? null;
  const done = m.items.filter((i) => i.state === "done").length;
  return (
    <Card className="gap-3 p-4" aria-label={`${m.stage.toUpperCase()} machine`}>
      <header className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <Icon aria-hidden className="size-4 text-muted-foreground" />
        <span className="font-medium">
          {m.stage.toUpperCase()} machine{m.analysis && " (analyses too)"}
        </span>
        {m.machine && <span className="text-xs text-muted-foreground">{m.machine}</span>}
        <Badge variant={m.phase === "failed" ? "destructive" : ended ? "outline" : "secondary"}>
          {PHASE[m.phase] ?? m.phase}
        </Badge>
        <span className="ml-auto text-xs tabular-nums text-muted-foreground">
          {rented > 0 && `${ended ? "ran" : "up"} ${elapsed(rented / 1000)}`}
          {cost > 0 && ` · ~$${cost.toFixed(2)}${ended ? "" : " so far"}`}
        </span>
      </header>

      <div className="text-sm" aria-label="Now">
        {m.phase === "working" &&
          working.map((i) => (
            <p key={i.seq}>
              <span className="font-medium">{short(i.file_name)}</span>: {i.step ?? "starting"}
              {i.started_at && (
                <span className="tabular-nums text-muted-foreground">
                  {" "}
                  · {elapsed(secs(i.started_at, now))}
                </span>
              )}
            </p>
          ))}
        {m.phase === "starting" && <p>RunPod is preparing the machine…</p>}
        {m.phase === "installing" && <p>{m.setup.at(-1)?.name ?? "Starting"}…</p>}
        {m.phase === "idle" && (
          <p>
            {m.stops_at
              ? `Nothing to do; it stops at ${clockTime(m.stops_at)} unless more recordings come.`
              : "Waiting for its next recording."}
          </p>
        )}
        {m.phase === "stopping" && <p>Removing the machine…</p>}
        {m.phase === "stopped" && (
          <p>
            Removed{m.ended_at ? ` at ${clockTime(m.ended_at)}` : ""}; it did {done} of{" "}
            {m.items.length} recordings.
          </p>
        )}
        {m.phase === "failed" && <p className="text-destructive">{m.error}</p>}
      </div>

      {(m.requested_at || m.setup.length > 0) && (
        <details open={m.phase === "installing" || m.phase === "starting"}>
          <summary className="cursor-pointer text-xs text-muted-foreground">
            Set-up
            {m.requested_at && setupEnd && m.phase !== "installing" && m.phase !== "starting"
              ? `: ready in ${elapsed(secs(m.requested_at, Date.parse(setupEnd)))}`
              : ""}
          </summary>
          <ol className="mt-1 space-y-0.5 text-xs">
            {m.requested_at && (
              <StepLine
                name="Getting a machine"
                from={m.requested_at}
                to={m.setup[0]?.started_at}
                now={now}
              />
            )}
            {m.setup.map((s) => (
              <StepLine key={s.name} name={s.name} from={s.started_at} to={s.ended_at} now={now} />
            ))}
          </ol>
        </details>
      )}

      <ol aria-label="Queue" className="divide-y rounded border text-sm">
        {m.items.map((i, n) => (
          <QueueLine key={i.seq} i={i} ahead={aheadOf(m.items, n)} now={now} />
        ))}
      </ol>
      {m.jobs_at_once > 1 && (
        <p className="text-xs text-muted-foreground">Takes {m.jobs_at_once} recordings at once.</p>
      )}
    </Card>
  );
}

function StepLine(props: { name: string; from?: string | null; to?: string | null; now: number }) {
  const { name, from, to, now } = props;
  return (
    <li className="flex gap-2">
      {to ? (
        <CheckIcon aria-hidden className="size-3.5 shrink-0 text-emerald-600" />
      ) : (
        <LoaderCircleIcon aria-hidden className="size-3.5 shrink-0 animate-spin" />
      )}
      <span className="min-w-0 flex-1">{name}</span>
      {from && (
        <span className="tabular-nums text-muted-foreground">
          {elapsed(secs(from, to ? Date.parse(to) : now))}
        </span>
      )}
    </li>
  );
}

function aheadOf(items: Item[], n: number) {
  return items.slice(0, n).filter((i) => i.state === "waiting" || i.state === "working").length;
}

function QueueLine({ i, ahead, now }: { i: Item; ahead: number; now: number }) {
  const took =
    i.started_at && i.ended_at
      ? elapsed(secs(i.started_at, Date.parse(i.ended_at)))
      : i.started_at
        ? elapsed(secs(i.started_at, now))
        : null;
  const what: Record<string, string> = {
    done: `Done${took ? ` in ${took}` : ""}`,
    working: `${i.step ?? "Starting"}${took ? ` · ${took}` : ""}`,
    failed: `Failed${i.step ? `: ${i.step}` : ""}`,
    cancelled: "Cancelled",
    "not reached": "Not reached; moved to another machine",
    waiting: ahead ? `Waiting (${ahead} ahead)` : "Next",
  };
  return (
    <li className="flex items-start gap-2 px-3 py-2" data-state={i.state}>
      <span className="mt-0.5 w-4 shrink-0 text-center text-xs tabular-nums text-muted-foreground">
        {i.seq}
      </span>
      <span className="mt-0.5 shrink-0">
        {i.state === "done" ? (
          <CheckIcon aria-hidden className="size-4 text-emerald-600" />
        ) : i.state === "working" ? (
          <LoaderCircleIcon aria-hidden className="size-4 animate-spin text-primary" />
        ) : i.state === "failed" ? (
          <XIcon aria-hidden className="size-4 text-destructive" />
        ) : (
          <CircleDashedIcon aria-hidden className="size-4 text-muted-foreground" />
        )}
      </span>
      <span className="min-w-0 flex-1">
        <span className="block truncate font-medium" title={i.file_name}>
          {short(i.file_name)}
        </span>
        <span
          className={cn(
            "block text-xs",
            i.state === "failed" ? "text-destructive" : "text-muted-foreground",
          )}
        >
          {what[i.state] ?? i.state}
        </span>
      </span>
    </li>
  );
}

/** A long file name, without its extension, kept readable. */
function short(name: string) {
  const base = name.replace(/\.[a-z0-9]{2,4}$/i, "");
  return base.length > 60 ? `${base.slice(0, 57)}…` : base;
}
