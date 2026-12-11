import { ActivityIcon, Clock3Icon, FileAudioIcon, PlusIcon, Settings2Icon } from "lucide-react";
import { useState } from "react";
import { useCreateRemoteJob, useRemoteConfiguration, useRemoteJobs } from "@/api/hooks";
import { PageHeader } from "@/components/PageHeader";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { JobCard } from "./JobCard";
import { RecordingSelection } from "./RecordingSelection";
import { RemoteDialog } from "./RemoteDialog";

export function RemoteJobsPage() {
  const jobs = useRemoteJobs();
  const config = useRemoteConfiguration();
  const create = useCreateRemoteJob();
  const [source, setSource] = useState("");
  const [project, setProject] = useState("");
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [pathOpen, setPathOpen] = useState(false);
  const projectId = Number(project || config.data?.projects[0]?.id || 0);
  const blockers = config.data?.blockers ?? [];
  const canStart = config.isSuccess && blockers.length === 0;
  const parents = (jobs.data ?? []).filter((job) => !job.batch_parent);
  const active = parents.filter((job) =>
    ["queued", "launching", "running", "cleaning_up", "reconciling", "cancelling"].includes(
      job.status,
    ),
  );
  const ordered = [...parents].sort(
    (a, b) =>
      Number(active.includes(b)) - Number(active.includes(a)) ||
      Date.parse(b.created_at) - Date.parse(a.created_at),
  );
  return (
    <section className="space-y-6" aria-labelledby="remote-title">
      <PageHeader
        id="remote-title"
        title="Remote processing"
        description="One shared GPU stage, then one shared CPU stage for your selected recordings."
        actions={
          <>
            <Button variant="outline" onClick={() => setPathOpen(true)}>
              <PlusIcon aria-hidden />
              Add by storage path
            </Button>
            <Button
              variant="outline"
              size="icon"
              aria-label="Processing configuration and limits"
              title="Configuration and limits"
              onClick={() => setSettingsOpen(true)}
            >
              <Settings2Icon aria-hidden />
            </Button>
          </>
        }
      />
      {blockers.length > 0 && (
        <p role="status" className="rounded-lg border border-warning/30 bg-warning/10 p-3 text-sm">
          Setup needed before starting: {blockers.join(", ")}
        </p>
      )}
      {(jobs.error ?? config.error) && <p role="alert">{(jobs.error ?? config.error)?.message}</p>}
      <div className="grid items-start gap-5 lg:grid-cols-2">
        <div className="min-w-0 space-y-3">
          <div className="flex items-center gap-3">
            <Label htmlFor="remote-project">Project</Label>
            <select
              id="remote-project"
              value={String(projectId)}
              onChange={(event) => setProject(event.target.value)}
              className="min-w-0 rounded-md border bg-background px-3 py-2 text-sm"
            >
              {config.data?.projects.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.name}
                </option>
              ))}
            </select>
          </div>
          <RecordingSelection key={projectId} projectId={projectId} canStart={canStart} />
        </div>
        <Card className="gap-4 border-primary/25 bg-primary/5 p-5 lg:mt-12">
          <h2 className="flex items-center gap-2 font-semibold">
            <ActivityIcon className="size-5 text-primary" aria-hidden />
            Processing overview
          </h2>
          <div className="grid grid-cols-3 gap-3">
            <div className="rounded-lg border bg-card p-3">
              <p className="text-xs text-muted-foreground">Active batches</p>
              <p className="mt-1 text-2xl font-semibold tabular-nums">{active.length}</p>
            </div>
            <div className="rounded-lg border bg-card p-3">
              <p className="text-xs text-muted-foreground">Prepared</p>
              <p className="mt-1 text-2xl font-semibold tabular-nums">
                {parents.filter((j) => j.status === "draft").length}
              </p>
            </div>
            <div className="rounded-lg border bg-card p-3">
              <p className="text-xs text-muted-foreground">Completed</p>
              <p className="mt-1 text-2xl font-semibold tabular-nums">
                {parents.filter((j) => j.status === "completed").length}
              </p>
            </div>
          </div>
          <p className="text-sm text-muted-foreground">
            Prepare a selection for free, then start its paid batch when ready. Setup runs once per
            stage; compute is released after each stage finishes.
          </p>
          <p className="flex items-start gap-2 text-xs text-muted-foreground">
            <Clock3Icon className="size-4 shrink-0" aria-hidden />
            Timers update every second. Progress refreshes every five seconds. Allocation times
            include startup and cleanup and are not a billing statement.
          </p>
        </Card>
      </div>
      <section className="space-y-4" aria-labelledby="batch-title">
        <div className="flex items-center gap-2 border-b pb-3">
          <ActivityIcon className="size-5 text-primary" aria-hidden />
          <h2 id="batch-title" className="text-xl font-semibold">
            Batch processing
          </h2>
          <span className="rounded-full bg-muted px-2 py-0.5 text-xs">{parents.length}</span>
        </div>
        {jobs.isPending && <p role="status">Loading jobs…</p>}
        {jobs.data?.length === 0 && (
          <Card className="items-center gap-2 p-8 text-center text-muted-foreground">
            <FileAudioIcon aria-hidden />
            <p>No remote jobs yet. Prepare a recording to see its progress here.</p>
          </Card>
        )}
        <div className="grid items-start gap-5 xl:grid-cols-2">
          {ordered.map((job) => (
            <JobCard key={job.id} job={job} fetchedAt={jobs.dataUpdatedAt} canStart={canStart} />
          ))}
        </div>
      </section>
      <RemoteDialog
        open={settingsOpen}
        onOpenChange={setSettingsOpen}
        title="Test configuration and limits"
        description="Current allocation choices and spending limits for new batches."
      >
        {config.data ? (
          <div className="space-y-3 text-sm">
            <p>GPU options: {config.data.gpu_candidates.join(", ")}</p>
            <p>
              CPU: {config.data.cpu_cores} vCPUs · {config.data.cpu_type} · up to $
              {config.data.cpu_max_hourly_usd.toFixed(2)}/hour
            </p>
            <p>
              GPU: up to ${config.data.gpu_max_hourly_usd.toFixed(2)}/hour · automatic stop after{" "}
              {Math.round(config.data.stage_timeout_seconds / 60)} minutes per stage.
            </p>
            <p className="text-muted-foreground">
              Any region. Setup time is included in the limit. Storage and transfer charges are
              extra. The GPU is released before CPU processing starts.
            </p>
          </div>
        ) : (
          <p>Loading configuration…</p>
        )}
      </RemoteDialog>
      <RemoteDialog
        open={pathOpen}
        onOpenChange={(open) => {
          if (!create.isPending) setPathOpen(open);
        }}
        title="Prepare a recording by path"
        description="Use a recording you have permission to process. Preparing saves a draft and starts no compute."
      >
        <form
          className="space-y-4"
          onSubmit={(event) => {
            event.preventDefault();
            create.mutate(
              { source_uri: source, project_id: projectId, authorized_media: true },
              {
                onSuccess: () => {
                  setPathOpen(false);
                  setSource("");
                },
              },
            );
          }}
        >
          <div className="space-y-2">
            <Label htmlFor="remote-source">Google Cloud Storage recording</Label>
            <Input
              id="remote-source"
              value={source}
              onChange={(event) => setSource(event.target.value)}
              placeholder="gs://voice-emotion/audio/recording.mp3"
              required
            />
          </div>
          <p className="text-sm text-muted-foreground">
            Project:{" "}
            {config.data?.projects.find((item) => item.id === projectId)?.name ??
              "Select a project first"}
          </p>
          {create.error && (
            <p role="alert" className="text-sm text-destructive">
              {create.error.message}
            </p>
          )}
          <Button type="submit" disabled={create.isPending || !source.trim() || !projectId}>
            {create.isPending ? "Preparing…" : "Prepare job"}
          </Button>
        </form>
      </RemoteDialog>
    </section>
  );
}
