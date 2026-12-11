import { BotIcon } from "lucide-react";
import { Link } from "react-router";

import { useDashboard, type Schemas } from "@/api/hooks";
import { LabelSwatch } from "@/components/LabelSwatch";
import { QueryState } from "@/components/QueryState";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Progress } from "@/components/ui/progress";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { hhmmss, labelName } from "@/lib/format";
import { cn } from "@/lib/utils";

type Emotion = Record<string, Schemas["EmotionCount"]>;
const EMOTIONS = ["standalone_laughter", "speaker_laughing_words", "speaker_smiling"] as const;
const JOB: Record<string, string> = {
  split: "Split by speaker",
  scan: "Find laughs",
  find: "Find laughs",
  build: "Build clips",
};
const JOB_STATUS: Record<string, string> = {
  done: "bg-emerald-500/15 text-emerald-700 dark:text-emerald-400",
  failed: "bg-destructive/15 text-destructive",
  running: "bg-primary/15 text-primary",
  queued: "bg-muted text-muted-foreground",
};

const clipsOf = (e: Emotion, label: string) => e[label]?.clips ?? 0;
const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;

/** What the dashboard adds below the dataset hours: where each recording and speaker stands,
 * the emotion found, who reviewed, the last two weeks of review work, and recent jobs. */
export function DashboardDetails() {
  const { data, isPending, error } = useDashboard();
  return (
    <QueryState isPending={isPending} error={error} skeleton={<Skeleton className="h-64" />}>
      {data && (
        <div className="space-y-4">
          <EmotionFound data={data} />
          <Recordings rows={data.recordings} />
          <div className="grid gap-4 lg:grid-cols-2">
            <Speakers rows={data.speakers} />
            <Reviewers rows={data.reviewers} spot={data.spot_checks} />
          </div>
          <div className="grid gap-4 lg:grid-cols-2">
            <Activity days={data.activity} />
            <Jobs runs={data.runs} />
          </div>
        </div>
      )}
    </QueryState>
  );
}

function EmotionFound({ data }: { data: Schemas["Dashboard"] }) {
  const rawHours = data.recordings.reduce((sum, r) => sum + (r.clips ? r.hours : 0), 0);
  return (
    <Card>
      <CardHeader>
        <CardTitle>Emotion found</CardTitle>
        <CardDescription>
          Clips carrying each label, and how much per hour of recordings that have clips
          {rawHours > 0 && ` (${rawHours.toFixed(1)} h)`}.
        </CardDescription>
      </CardHeader>
      <CardContent>
        <dl className="grid gap-3 sm:grid-cols-3">
          {EMOTIONS.map((label) => {
            const e = data.emotion[label];
            return (
              <div key={label} className="rounded-lg border p-3">
                <dt className="flex items-center gap-2 text-sm text-muted-foreground">
                  <LabelSwatch label={label} />
                  {labelName(label)}
                </dt>
                <dd className="mt-1 text-2xl font-semibold tabular-nums">{e?.clips ?? 0}</dd>
                <p className="text-xs text-muted-foreground tabular-nums">
                  {(e?.seconds ?? 0).toFixed(0)} s
                  {rawHours > 0 && ` · ${((e?.clips ?? 0) / rawHours).toFixed(1)} clips per hour`}
                </p>
              </div>
            );
          })}
        </dl>
      </CardContent>
    </Card>
  );
}

function Recordings({ rows }: { rows: Schemas["DashboardRecording"][] }) {
  return (
    <Card className="py-0">
      <CardHeader className="pt-6">
        <CardTitle>Recordings</CardTitle>
        <CardDescription>
          How far each recording has got: clips cut, reviewed, ready.
        </CardDescription>
      </CardHeader>
      <Table aria-label="Progress per recording">
        <TableHeader>
          <TableRow className="bg-muted/40 hover:bg-muted/40">
            <TableHead className="w-10 pl-6">#</TableHead>
            <TableHead>Recording</TableHead>
            <TableHead className="text-right">Length</TableHead>
            <TableHead className="text-right">Clips</TableHead>
            <TableHead className="w-48">Reviewed</TableHead>
            <TableHead className="text-right">Ready</TableHead>
            <TableHead className="pr-6 text-right">Laughs · smiles</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {rows.map((r) => {
            const done = r.approved + r.rejected;
            const pct = r.clips ? Math.round((done / r.clips) * 100) : 0;
            const laughs =
              clipsOf(r.emotion, "standalone_laughter") +
              clipsOf(r.emotion, "speaker_laughing_words");
            return (
              <TableRow key={r.id} className="relative">
                <TableCell className="pl-6 text-muted-foreground tabular-nums">{r.seq}</TableCell>
                <TableCell>
                  {/* the link covers the row: a click anywhere opens the recording */}
                  <Link
                    to={`/library/${r.id}`}
                    title={r.file_name}
                    className="block max-w-96 truncate font-medium after:absolute after:inset-0 hover:underline"
                  >
                    {r.file_name}
                  </Link>
                </TableCell>
                <TableCell className="text-right tabular-nums">{hhmmss(r.hours * 3600)}</TableCell>
                <TableCell className="text-right tabular-nums">{r.clips || "—"}</TableCell>
                <TableCell>
                  {r.clips ? (
                    <div className="flex items-center gap-2">
                      <Progress value={pct} aria-label={`${pct}% reviewed`} className="h-1.5" />
                      <span className="w-9 text-right text-xs text-muted-foreground tabular-nums">
                        {pct}%
                      </span>
                    </div>
                  ) : (
                    <span className="text-xs text-muted-foreground">not split yet</span>
                  )}
                </TableCell>
                <TableCell className="text-right tabular-nums">
                  {r.clips ? r.eligible : "—"}
                </TableCell>
                <TableCell className="pr-6 text-right tabular-nums">
                  {r.clips ? `${laughs} · ${clipsOf(r.emotion, "speaker_smiling")}` : "—"}
                </TableCell>
              </TableRow>
            );
          })}
        </TableBody>
      </Table>
    </Card>
  );
}

function Speakers({ rows }: { rows: Schemas["DashboardSpeaker"][] }) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>Speakers</CardTitle>
        <CardDescription>Clips per voice, and the emotion found in each.</CardDescription>
      </CardHeader>
      <CardContent>
        <Table aria-label="Clips per speaker">
          <TableHeader>
            <TableRow>
              <TableHead>Speaker</TableHead>
              <TableHead className="text-right">Clips</TableHead>
              <TableHead className="text-right">Approved</TableHead>
              <TableHead className="text-right">Laughs</TableHead>
              <TableHead className="text-right">Smiles</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {rows.slice(0, 10).map((sp) => (
              <TableRow key={sp.id}>
                <TableCell>
                  <Link
                    to={`/clips?speaker=${sp.id}`}
                    title={sp.name}
                    className="block max-w-48 truncate hover:underline"
                  >
                    {sp.name}
                  </Link>
                </TableCell>
                <TableCell className="text-right tabular-nums">{sp.clips}</TableCell>
                <TableCell className="text-right tabular-nums">{sp.approved}</TableCell>
                <TableCell className="text-right tabular-nums">
                  {clipsOf(sp.emotion, "standalone_laughter") +
                    clipsOf(sp.emotion, "speaker_laughing_words")}
                </TableCell>
                <TableCell className="text-right tabular-nums">
                  {clipsOf(sp.emotion, "speaker_smiling")}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </CardContent>
    </Card>
  );
}

function Reviewers({
  rows,
  spot,
}: {
  rows: Schemas["DashboardReviewer"][];
  spot: Record<string, number>;
}) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>Reviewers</CardTitle>
        <CardDescription>
          Spot checks of machine approvals: {spot.waiting ?? 0} waiting, {spot.confirmed ?? 0}{" "}
          confirmed, {spot.rejected ?? 0} rejected.
        </CardDescription>
      </CardHeader>
      <CardContent>
        {rows.length === 0 ? (
          <p className="py-6 text-center text-sm text-muted-foreground">No reviews yet.</p>
        ) : (
          <Table aria-label="Work per reviewer">
            <TableHeader>
              <TableRow>
                <TableHead>Who</TableHead>
                <TableHead className="text-right">Approved</TableHead>
                <TableHead className="text-right">Labels</TableHead>
                <TableHead className="text-right">Changes</TableHead>
                <TableHead className="text-right">Last active</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.map((r) => (
                <TableRow key={r.handle}>
                  <TableCell>
                    <span className="flex items-center gap-1.5" title={r.name}>
                      {r.machine && (
                        <BotIcon aria-hidden className="size-3.5 text-muted-foreground" />
                      )}
                      <span className="max-w-40 truncate">{r.machine ? "Automatic" : r.name}</span>
                    </span>
                  </TableCell>
                  <TableCell className="text-right tabular-nums">{r.approved}</TableCell>
                  <TableCell className="text-right tabular-nums">{r.labels}</TableCell>
                  <TableCell className="text-right tabular-nums">{r.changes}</TableCell>
                  <TableCell className="text-right text-muted-foreground">
                    {r.last_active ? new Date(r.last_active).toLocaleDateString() : "—"}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </CardContent>
    </Card>
  );
}

function Activity({ days }: { days: Schemas["DashboardDay"][] }) {
  const top = Math.max(1, ...days.map((d) => d.people + d.machine));
  const people = days.reduce((sum, d) => sum + d.people, 0);
  return (
    <Card>
      <CardHeader>
        <CardTitle>Review activity</CardTitle>
        <CardDescription>
          Clip changes per day, the last two weeks: {plural(people, "change")} by people.
        </CardDescription>
      </CardHeader>
      <CardContent>
        <div className="flex h-36 items-end gap-1" role="img" aria-label="Clip changes per day">
          {days.map((d) => {
            const total = d.people + d.machine;
            return (
              <div
                key={d.day}
                className="flex h-full flex-1 flex-col justify-end"
                title={`${new Date(d.day).toLocaleDateString()}: ${d.people} by people, ${d.machine} automatic`}
              >
                <div
                  className="rounded-t-sm bg-muted-foreground/30"
                  style={{ height: `${(d.machine / top) * 100}%` }}
                />
                <div
                  className={cn("bg-primary", d.machine === 0 && "rounded-t-sm")}
                  style={{ height: `${(d.people / top) * 100}%` }}
                />
                {total === 0 && <div className="h-px bg-border" />}
              </div>
            );
          })}
        </div>
        <div className="mt-2 flex justify-between text-xs text-muted-foreground">
          <span>{days[0] ? new Date(days[0].day).toLocaleDateString() : ""}</span>
          <span className="flex items-center gap-3">
            <span className="flex items-center gap-1">
              <span className="size-2 rounded-sm bg-primary" /> people
            </span>
            <span className="flex items-center gap-1">
              <span className="size-2 rounded-sm bg-muted-foreground/30" /> automatic
            </span>
          </span>
          <span>today</span>
        </div>
      </CardContent>
    </Card>
  );
}

function Jobs({ runs }: { runs: Schemas["DashboardRun"][] }) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>Recent jobs</CardTitle>
        <CardDescription>Splits, scans and builds, newest first.</CardDescription>
      </CardHeader>
      <CardContent>
        {runs.length === 0 ? (
          <p className="py-6 text-center text-sm text-muted-foreground">No jobs yet.</p>
        ) : (
          <ul className="divide-y">
            {runs.map((r) => (
              <li key={r.id} className="flex items-start gap-3 py-2 text-sm">
                <Badge className={cn("mt-0.5 w-16 justify-center", JOB_STATUS[r.status])}>
                  {r.status}
                </Badge>
                <div className="min-w-0 flex-1">
                  <p className="font-medium">
                    {JOB[r.kind] ?? r.kind}
                    {r.minutes != null && (
                      <span className="font-normal text-muted-foreground tabular-nums">
                        {" "}
                        · {r.minutes < 1 ? "<1" : r.minutes.toFixed(0)} min
                      </span>
                    )}
                  </p>
                  {r.source_id != null && (
                    <Link
                      to={`/library/${r.source_id}`}
                      className="block truncate text-xs text-muted-foreground hover:underline"
                      title={r.recording ?? undefined}
                    >
                      {r.recording}
                    </Link>
                  )}
                  {r.error && (
                    <p className="truncate text-xs text-destructive" title={r.error}>
                      {r.error}
                    </p>
                  )}
                </div>
                <span className="shrink-0 text-xs text-muted-foreground">
                  {new Date(r.started_at).toLocaleString([], {
                    month: "short",
                    day: "numeric",
                    hour: "2-digit",
                    minute: "2-digit",
                  })}
                </span>
              </li>
            ))}
          </ul>
        )}
      </CardContent>
    </Card>
  );
}
