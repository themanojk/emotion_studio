import { AudioLinesIcon, FolderOpenIcon, RadarIcon, UsersIcon, XIcon } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router";
import { toast } from "sonner";

import { sourcePreviewUrl } from "@/api/client";
import {
  type ProcessJob,
  type Where,
  useProcessMany,
  useRemoteConfiguration,
  useSources,
} from "@/api/hooks";
import { EmptyState } from "@/components/EmptyState";
import { PageHeader } from "@/components/PageHeader";
import { QueryState } from "@/components/QueryState";
import { TableSkeleton } from "@/components/TableSkeleton";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
  stickyEnd,
} from "@/components/ui/table";
import { hhmmss } from "@/lib/format";

import { JobHistory } from "./JobHistory";
import { ProcessingCell } from "./ProcessingCell";
import { MachinesPanel } from "./MachinesPanel";
import { ProcessingPanel } from "./ProcessingPanel";
import { SourceSpeakers } from "./SourceSpeakers";
import { RightsCell } from "./RightsCell";
import { UploadButton } from "./UploadButton";
import { YouTubeImport } from "./YouTubeImport";

const TRACKED = "library.tracked"; // recordings sent to process together, kept across reloads

function useTracked() {
  const [ids, setIds] = useState<number[]>(() => {
    try {
      return JSON.parse(localStorage.getItem(TRACKED) ?? "[]") as number[];
    } catch {
      return [];
    }
  });
  useEffect(() => localStorage.setItem(TRACKED, JSON.stringify(ids)), [ids]);
  return [ids, setIds] as const;
}

const JOB_WORDS: Record<ProcessJob, string> = {
  analyse: "Analyse audio",
  find: "Find laughs",
  split: "Split by speaker",
};

/** The recordings the studio knows about. Pick several to process them together and follow them
 * in one place; every job's steps and log stay viewable after it ends. */
export function LibraryPage() {
  const { data, isPending, error } = useSources();
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [tracked, setTracked] = useTracked();
  const [history, setHistory] = useState<number | null>(null);
  const process = useProcessMany();
  const [where, setWhere] = useState<Where>("here");
  const remote = useRemoteConfiguration();
  const gpuBlocked = remote.data?.blockers.length
    ? `Remote GPU isn't set up: ${remote.data.blockers.join(", ")}`
    : !remote.data
      ? "Checking the remote GPU setup…"
      : null;
  const onGpu = where !== "here"; // on rented machines: a GPU, or a CPU machine only
  const known = useMemo(() => new Set(data?.map((s) => s.id)), [data]);
  // in the panel: what's being processed now, what was sent together, and what's picked
  const busy = data
    ?.filter((s) => s.progress?.state === "queued" || s.progress?.state === "running")
    .map((s) => s.id);
  const shown = [...new Set([...(busy ?? []), ...tracked, ...selected])].filter(
    (id) => !data || known.has(id),
  );
  const all = (data?.length ?? 0) > 0 && selected.size === data?.length;
  const toggle = (id: number, on: boolean) =>
    setSelected((cur) => {
      const next = new Set(cur);
      if (on) next.add(id);
      else next.delete(id);
      return next;
    });
  // the bar's buttons act on the ticked recordings; a row's own button on that one, on this Mac
  const run = (job: ProcessJob, only?: number) => {
    const ids = only != null ? [only] : [...selected];
    const at: Where = only != null ? "here" : where;
    process.mutate(
      { source_ids: ids, job, where: at },
      {
        onSuccess: (results) => {
          const queued = results.filter((r) => r.run);
          const refused = results.filter((r) => r.error);
          setTracked((cur) => [...new Set([...queued.map((r) => r.source_id), ...cur])]);
          if (only == null) setSelected(new Set());
          if (queued.length > 0)
            toast.success(
              `${JOB_WORDS[job]}${at === "gpu" ? " on a remote GPU" : at === "cpu" ? " on a remote CPU machine" : ""}: ${queued.length} recording${queued.length === 1 ? "" : "s"} queued`,
            );
          for (const r of refused) {
            const name = data?.find((s) => s.id === r.source_id)?.file_name ?? `#${r.source_id}`;
            toast.error(`${name}: ${r.error}`);
          }
        },
        onError: (e) => toast.error(e.message),
      },
    );
  };
  return (
    <section aria-labelledby="lib-title" className="space-y-6">
      <PageHeader
        id="lib-title"
        title="Library"
        description="Source recordings. Upload, then Analyse audio (who speaks when and the laughter scores, worked out once), then Find laughs: listen, answer Yes or No, and build clips from the Yes answers. Tick several recordings to process them together. The originals are never changed."
        actions={<UploadButton />}
      />
      <YouTubeImport />
      {selected.size > 0 && (
        <div
          role="toolbar"
          aria-label="Selected recordings"
          className="sticky top-2 z-10 flex flex-wrap items-center gap-2 rounded-lg border bg-background/95 p-2 pl-4 shadow-sm backdrop-blur"
        >
          <span className="mr-auto text-sm font-medium">{selected.size} selected</span>
          <ToggleGroup
            type="single"
            size="sm"
            variant="outline"
            spacing={0}
            value={where}
            onValueChange={(v) => v && setWhere(v as Where)}
            aria-label="Where to run"
          >
            <ToggleGroupItem
              value="here"
              title="On this Mac's workers: free, one job of a kind at a time"
            >
              This Mac
            </ToggleGroupItem>
            <ToggleGroupItem
              value="gpu"
              disabled={gpuBlocked != null}
              title={
                gpuBlocked ??
                "On rented machines: a GPU finds who speaks when; a split's clips are then made on a CPU machine. Several recordings share one GPU and one CPU machine, in turn. Costs money (owners and admins)."
              }
            >
              Remote GPU
            </ToggleGroupItem>
            <ToggleGroupItem
              value="cpu"
              disabled={gpuBlocked != null}
              title={
                gpuBlocked?.replace("Remote GPU", "Remote processing") ??
                "On one rented CPU machine, no GPU: it finds who speaks when on its cores (3 to 5 times slower than a GPU, about the same price), then for a split makes the clips too. Recordings take turns on it. Costs money (owners and admins)."
              }
            >
              Remote CPU
            </ToggleGroupItem>
          </ToggleGroup>
          <Button
            size="sm"
            disabled={process.isPending}
            onClick={() => run("analyse")}
            title="Who speaks when, and the laughter scores: worked out once, then reused"
          >
            <AudioLinesIcon aria-hidden /> Analyse audio
          </Button>
          <Button
            size="sm"
            variant="outline"
            disabled={process.isPending || onGpu}
            title={onGpu ? "Runs on this Mac (it takes seconds after an analysis)" : undefined}
            onClick={() => run("find")}
          >
            <RadarIcon aria-hidden /> Find laughs
          </Button>
          <Button
            size="sm"
            variant="outline"
            disabled={process.isPending}
            title={
              where === "gpu"
                ? "Who speaks when on a GPU, then a CPU machine transcribes and cuts the clips; they come into the Library"
                : where === "cpu"
                  ? "Who speaks when, then the transcribing and cutting, all on one rented CPU machine; the clips come into the Library"
                  : undefined
            }
            onClick={() => run("split")}
          >
            <UsersIcon aria-hidden /> Split by speaker
          </Button>
          <Button size="sm" variant="ghost" onClick={() => setSelected(new Set())}>
            <XIcon aria-hidden /> Clear
          </Button>
        </div>
      )}
      <MachinesPanel />
      <ProcessingPanel
        sourceIds={shown}
        onHistory={setHistory}
        onClear={
          tracked.length > 0
            ? () => setTracked((cur) => cur.filter((id) => busy?.includes(id)))
            : undefined
        }
      />
      <JobHistory sourceId={history} onClose={() => setHistory(null)} />
      <Card className="py-0">
        <QueryState isPending={isPending} error={error} skeleton={<TableSkeleton rows={3} />}>
          {data?.length === 0 ? (
            <EmptyState icon={FolderOpenIcon} title="No recordings yet">
              Upload a recording (wav, mp3, m4a, flac…) with the button above.
            </EmptyState>
          ) : (
            <Table>
              <TableHeader>
                <TableRow className="bg-muted/40 hover:bg-muted/40">
                  <TableHead className="w-10 pl-4">
                    <Checkbox
                      aria-label="Select all recordings"
                      checked={all ? true : selected.size > 0 ? "indeterminate" : false}
                      onCheckedChange={(on) =>
                        setSelected(on === true ? new Set(data?.map((s) => s.id)) : new Set())
                      }
                    />
                  </TableHead>
                  <TableHead className="w-12">#</TableHead>
                  <TableHead>File</TableHead>
                  <TableHead>Length</TableHead>
                  <TableHead>Processing</TableHead>
                  <TableHead>Preview (30 sec)</TableHead>
                  <TableHead>Speakers</TableHead>
                  <TableHead>Rights</TableHead>
                  <TableHead>Added</TableHead>
                  <TableHead className={`pr-4 text-right ${stickyEnd}`}>
                    <span className="sr-only">Actions</span>
                  </TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {data?.map((s) => (
                  <TableRow key={s.id} data-state={selected.has(s.id) ? "selected" : undefined}>
                    <TableCell className="pl-4">
                      <Checkbox
                        aria-label={`Select ${s.file_name}`}
                        checked={selected.has(s.id)}
                        onCheckedChange={(on) => toggle(s.id, on === true)}
                      />
                    </TableCell>
                    <TableCell className="text-muted-foreground tabular-nums">{s.id}</TableCell>
                    <TableCell className="font-medium">
                      <Link
                        to={`/library/${s.id}`}
                        title={s.file_name}
                        className="block max-w-80 truncate hover:underline"
                      >
                        {s.file_name}
                      </Link>
                    </TableCell>
                    <TableCell className="tabular-nums">
                      {s.duration_s == null ? "?" : hhmmss(s.duration_s)}
                    </TableCell>
                    <TableCell className="min-w-52 whitespace-normal">
                      <button
                        type="button"
                        className="rounded-md text-left outline-none focus-visible:ring-2 focus-visible:ring-ring hover:opacity-80"
                        onClick={() => setHistory(s.id)}
                        title="Job history: each step's times and the log"
                      >
                        <ProcessingCell progress={s.progress} />
                      </button>
                    </TableCell>
                    <TableCell>
                      <audio
                        controls
                        preload="none"
                        src={sourcePreviewUrl(s.id)}
                        aria-label={`Preview ${s.file_name}`}
                        className="h-9 w-56"
                      >
                        <track kind="captions" />
                      </audio>
                    </TableCell>
                    <TableCell>
                      <SourceSpeakers source={s} />
                    </TableCell>
                    <TableCell>
                      <RightsCell source={s} />
                    </TableCell>
                    <TableCell className="text-muted-foreground">
                      {new Date(s.added_at).toLocaleDateString()}
                    </TableCell>
                    <TableCell className={`pr-4 text-right ${stickyEnd}`}>
                      {s.progress?.state === "queued" || s.progress?.state === "running" ? (
                        <Button asChild size="sm" variant="outline">
                          <Link to={`/library/${s.id}`}>
                            <FolderOpenIcon aria-hidden /> Open
                          </Link>
                        </Button>
                      ) : !s.progress?.analysed && !s.progress?.moments && !s.progress?.clips ? (
                        <Button
                          size="sm"
                          disabled={process.isPending}
                          title="Who speaks when, and the laughter scores: worked out once on this Mac (tick it and choose Remote GPU to use a GPU)"
                          onClick={() => run("analyse", s.id)}
                        >
                          <AudioLinesIcon aria-hidden /> Analyse audio
                        </Button>
                      ) : s.progress.analysed && !s.progress.moments && !s.progress.clips ? (
                        <Button asChild size="sm">
                          <Link to={`/library/${s.id}`}>
                            <RadarIcon aria-hidden /> Find laughs
                          </Link>
                        </Button>
                      ) : (
                        <Button asChild size="sm" variant="outline">
                          <Link to={`/library/${s.id}`}>
                            <FolderOpenIcon aria-hidden /> Open
                          </Link>
                        </Button>
                      )}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </QueryState>
      </Card>
    </section>
  );
}
