import { useEffect, useRef, useState } from "react";

import {
  type RemoteJob,
  useCreateRemoteJob,
  useRemoteConfiguration,
  useRemoteJobAction,
  useRemoteJobs,
} from "@/api/hooks";
import { RecordingSelection } from "./RecordingSelection";

import { PageHeader } from "@/components/PageHeader";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

function duration(seconds: number) {
  const whole = Math.floor(seconds);
  return `${Math.floor(whole / 3600)}h ${Math.floor((whole % 3600) / 60)}m ${whole % 60}s`;
}

const STATUS: Record<string, string> = {
  batched: "Managed by shared batch",
  draft: "Ready for review",
  queued: "Waiting for coordinator",
  launching: "Provisioning",
  running: "Processing",
  cleaning_up: "Releasing compute",
  reconciling: "Checking pod creation",
  cancelling: "Stopping compute",
  cancelled: "Cancelled",
  completed: "Complete",
  failed: "Failed",
};

function stepLabel(step: string) {
  const labels: Record<string, string> = {
    "Speaker analysis: segmentation": "Detecting speech",
    "Speaker analysis: embeddings": "Identifying speaker voices",
    "Speaker analysis: speaker_counting": "Detecting speaker overlap",
    "Speaker analysis: discrete_diarization": "Finalizing speaker intervals",
    "Detecting sound events": "Detecting laughter and sound events",
  };
  return labels[step] ?? step;
}

function JobCard({
  job,
  canStart,
  fetchedAt,
}: {
  job: RemoteJob;
  canStart: boolean;
  fetchedAt: number;
}) {
  const action = useRemoteJobAction();
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);
  const progress = job.progress;
  const [remaining, setRemaining] = useState<number | null>(null);
  const sample = useRef<{ step: string; completed: number; time: number } | null>(null);
  useEffect(() => {
    const timer = window.setInterval(() => {
      const completed = progress.completed;
      const total = progress.total;
      const time = Date.now();
      const previous = sample.current;
      if (completed == null || total == null || completed >= total) {
        sample.current = null;
        setRemaining(null);
      } else if (!previous || previous.step !== progress.step || completed < previous.completed) {
        sample.current = { step: progress.step, completed, time };
        setRemaining(null);
      } else if (completed > previous.completed && time > previous.time) {
        setRemaining(
          ((total - completed) * (time - previous.time)) / (completed - previous.completed) / 1000,
        );
      }
    }, 1000);
    return () => window.clearInterval(timer);
  }, [progress.step, progress.completed, progress.total]);
  const percentage =
    progress.total != null && progress.total > 0 && progress.completed != null
      ? Math.min(100, Math.max(0, Math.round((100 * progress.completed) / progress.total)))
      : null;
  const terminal = ["batched", "draft", "completed", "failed", "cancelled"].includes(job.status);
  const stale =
    !terminal && (!progress.updated_at || now - Date.parse(progress.updated_at) > 90000);
  const coordinatorStale = !terminal && now - Date.parse(job.updated_at) > 60000;
  const sinceFetch = Math.max(0, (now - fetchedAt) / 1000);
  const gpuSeconds =
    job.gpu_seconds +
    (!terminal && job.stage === "gpu" && job.gpu_status !== "pending" ? sinceFetch : 0);
  const cpuSeconds =
    job.cpu_seconds +
    (!terminal && job.stage === "cpu" && job.cpu_status !== "pending" ? sinceFetch : 0);
  const stepSeconds =
    (progress.step_elapsed_seconds || 0) +
    (!terminal && progress.updated_at
      ? Math.max(0, (now - Date.parse(progress.updated_at)) / 1000)
      : 0);
  const filename =
    job.recording_count > 1
      ? `Batch · ${job.recording_count} recordings`
      : (job.source_uri.split("/").at(-1) ?? "Recording");
  return (
    <Card className="space-y-4 p-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 className="break-words font-semibold">{filename}</h2>
          {progress.current_recording && (
            <p className="text-sm">
              Current: {progress.current_recording} · {progress.batch_completed ?? 0} of{" "}
              {progress.batch_total ?? job.recording_count} recordings finished in this stage
            </p>
          )}
          <p className="text-sm text-muted-foreground">
            {STATUS[job.status] ?? job.status} · {job.stage.toUpperCase()} stage
          </p>
        </div>
        <div className="flex gap-2">
          {["draft", "failed", "cancelled"].includes(job.status) && (
            <Button
              disabled={!canStart || action.isPending}
              onClick={() => action.mutate({ id: job.id, action: "start" })}
            >
              Start paid processing
            </Button>
          )}
          {!terminal && (
            <Button
              variant="outline"
              disabled={action.isPending || job.status === "cancelling"}
              onClick={() => action.mutate({ id: job.id, action: "cancel" })}
            >
              Cancel job
            </Button>
          )}
        </div>
      </div>
      <div className="grid gap-3 sm:grid-cols-2">
        <div className="rounded-md border p-3">
          <p className="font-medium">GPU · {job.gpu_status}</p>
          <p className="text-sm text-muted-foreground">
            {job.gpu_type ?? "Waiting for allocation"}
          </p>
          <p className="text-sm">Total allocated time: {duration(gpuSeconds)}</p>
        </div>
        <div className="rounded-md border p-3">
          <p className="font-medium">CPU · {job.cpu_status}</p>
          <p className="text-sm text-muted-foreground">
            {job.allocated_cpu_cores || 0} cores allocated ·{" "}
            {terminal ? 0 : progress.active_workers || 0} workers with assigned clips
          </p>
          <p className="text-sm">
            Worker limit: {job.configured_cpu_workers} · Total allocated time:{" "}
            {duration(cpuSeconds)}
          </p>
          <p className="text-sm">
            Uploads in flight: {terminal ? 0 : (progress.active_uploads ?? 0)} /{" "}
            {progress.upload_worker_limit ?? 0}
          </p>
          <p className="text-sm">
            CPU use:{" "}
            {progress.cpu_cores_used == null
              ? progress.metrics_source === "unavailable" || job.status === "completed"
                ? "Unavailable for this attempt"
                : "Awaiting measurements"
              : `${progress.cpu_cores_used.toFixed(1)} cores (${(progress.cpu_utilization_percent ?? 0).toFixed(0)}% of capacity)`}
          </p>
          <p className="text-sm">
            RAM:{" "}
            {progress.memory_bytes == null
              ? progress.metrics_source === "unavailable" || job.status === "completed"
                ? "Unavailable for this attempt"
                : "Awaiting measurements"
              : `${(progress.memory_bytes / 1073741824).toFixed(2)} GiB / ${((progress.memory_limit_bytes ?? 0) / 1073741824).toFixed(0)} GiB · peak ${((progress.memory_peak_bytes ?? 0) / 1073741824).toFixed(2)} GiB`}
          </p>
          <p className="text-xs text-muted-foreground">
            RAM includes the container file cache. Resource samples are saved with the results.
          </p>
          <p className="text-sm">
            Clips transcribed: {progress.completed_clips ?? 0} /{" "}
            {progress.total_clips ?? "not planned yet"}
          </p>
        </div>
      </div>
      <dl className="grid gap-4 sm:grid-cols-4">
        <div>
          <dt className="text-sm text-muted-foreground">GPU allocation time</dt>
          <dd className="font-medium tabular-nums">{duration(gpuSeconds)}</dd>
        </div>
        <div>
          <dt className="text-sm text-muted-foreground">CPU allocation time</dt>
          <dd className="font-medium tabular-nums">{duration(cpuSeconds)}</dd>
        </div>
        <div>
          <dt className="text-sm text-muted-foreground">Recording duration</dt>
          <dd>
            {progress.duration_ms == null
              ? "Pending analysis"
              : duration(progress.duration_ms / 1000)}
          </dd>
        </div>
        <div>
          <dt className="text-sm text-muted-foreground">Transcribed audio</dt>
          <dd>
            {progress.processed_audio_ms == null
              ? "Pending transcription"
              : duration(progress.processed_audio_ms / 1000)}
          </dd>
        </div>
      </dl>
      <div className="space-y-2">
        {!terminal && (
          <p className="text-sm text-muted-foreground">
            {coordinatorStale ? "Coordinator update delayed" : "Coordinator connected"}
            {job.provider_status ? ` · Compute: ${job.provider_status.toLowerCase()}` : ""}
          </p>
        )}
        <div className="flex justify-between gap-2 text-sm">
          <span className="font-semibold">
            {terminal ? "Last step" : "Current step"}: {stepLabel(progress.step)}
          </span>
          <span className="tabular-nums">
            {percentage == null ? "Percentage unavailable" : `${percentage}% of this step`}
          </span>
        </div>
        <progress
          aria-label={`${filename}: ${progress.step}`}
          value={percentage ?? undefined}
          max={100}
          className="h-3 w-full accent-primary"
        />
        <p className="text-sm">Time in this step: {duration(stepSeconds)}</p>
        {progress.analyzed_audio_ms != null && progress.duration_ms != null && (
          <p className="text-sm">
            Audio covered in this pass: {duration(progress.analyzed_audio_ms / 1000)} /{" "}
            {duration(progress.duration_ms / 1000)}
            {progress.unit === "audio windows"
              ? " (approximate; later analysis passes remain)"
              : ""}
          </p>
        )}
        {progress.completed != null &&
          progress.total != null &&
          progress.unit !== "audio windows" && (
            <p className="text-sm text-muted-foreground">
              {Math.round(progress.completed)} / {Math.round(progress.total)} {progress.unit}
            </p>
          )}
        {stale && (
          <p className="text-sm text-muted-foreground">
            {coordinatorStale
              ? "The coordinator has not reported recently. Check its connection."
              : "No new worker checkpoint yet. Setup and model loading can continue without a percentage; the coordinator is still monitoring the pod."}
          </p>
        )}
        {!terminal && (
          <p className="text-sm text-muted-foreground">
            {remaining != null && !stale
              ? `Estimated time left in this step: ${duration(remaining)}. Based on observed throughput; later steps are not included.`
              : "Time remaining: not available until measurable processing progress arrives."}
          </p>
        )}
      </div>
      <div className="space-y-2">
        <h3 className="font-medium">Step history and durations</h3>
        {job.timeline?.length ? (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead>
                <tr>
                  <th className="py-2">Stage / attempt</th>
                  <th>Step</th>
                  <th>Status</th>
                  <th>Duration</th>
                </tr>
              </thead>
              <tbody>
                {job.timeline.map((item, index) => (
                  <tr key={`${item.stage}-${item.attempt}-${index}`} className="border-t">
                    <td className="py-2">
                      {item.stage.toUpperCase()} / {item.attempt}
                    </td>
                    <td>{stepLabel(item.name)}</td>
                    <td>{item.status}</td>
                    <td className="tabular-nums">
                      {duration(
                        !terminal && item.status === "running"
                          ? Math.max(
                              item.elapsed_seconds,
                              (now - Date.parse(item.started_at)) / 1000,
                            )
                          : item.elapsed_seconds,
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <p className="text-sm text-muted-foreground">
            Detailed step timings will appear on the next attempt.
          </p>
        )}
        <p className="text-sm text-muted-foreground">
          GPU: allocation → dependencies → source download → speech and speakers → laughter → save
          and release. CPU: allocation → dependencies → clip creation → transcription → save and
          release.
        </p>
        {!terminal && job.auto_stop_at && (
          <p className="text-sm">
            Automatic compute stop: {new Date(job.auto_stop_at).toLocaleTimeString()}
          </p>
        )}
      </div>
      {job.error && (
        <p role="alert" className="text-sm text-destructive">
          {job.error}
        </p>
      )}
      {action.error && (
        <p role="alert" className="text-sm text-destructive">
          {action.error.message}
        </p>
      )}
      <details className="text-sm">
        <summary className="cursor-pointer">Job details</summary>
        <dl className="mt-2 space-y-2 break-all text-muted-foreground">
          <div>
            <dt>Selected GPU</dt>
            <dd>{job.gpu_type ?? "Not allocated"}</dd>
          </div>
          <div>
            <dt>Current stage compute rate</dt>
            <dd>
              {job.stage_hourly_usd == null
                ? "Pending placement"
                : `$${job.stage_hourly_usd.toFixed(2)}/hour`}
            </dd>
          </div>
          <div>
            <dt>Output folder</dt>
            <dd>{job.output_uri}</dd>
          </div>
          <div>
            <dt>Provider state</dt>
            <dd>{job.provider_status ?? "Not allocated"}</dd>
          </div>
          <div>
            <dt>Last coordinator update</dt>
            <dd>{new Date(job.updated_at).toLocaleString()}</dd>
          </div>
          <div>
            <dt>Last worker update</dt>
            <dd>
              {progress.updated_at ? new Date(progress.updated_at).toLocaleString() : "None yet"}
            </dd>
          </div>
        </dl>
      </details>
    </Card>
  );
}

export function RemoteJobsPage() {
  const jobs = useRemoteJobs();
  const config = useRemoteConfiguration();
  const create = useCreateRemoteJob();
  const [source, setSource] = useState("");
  const [project, setProject] = useState("");
  const projectId = Number(project || config.data?.projects[0]?.id || 0);
  const blockers = config.data?.blockers ?? [];
  return (
    <section className="space-y-6" aria-labelledby="remote-title">
      <PageHeader
        id="remote-title"
        title="Remote processing"
        description="Analyze speakers and sound events on a GPU, then create and transcribe clips on a separate CPU worker. Results remain unreviewed."
      />
      <p className="text-sm text-muted-foreground">
        Updates every five seconds. Allocation times include startup and cleanup; they are
        estimates, not a billing statement or GPU utilization measurement.
      </p>
      {config.data && (
        <Card className="space-y-2 p-5">
          <h2 className="font-semibold">Test configuration and limits</h2>
          <p className="text-sm">GPU options: {config.data.gpu_candidates.join(", ")}</p>
          <p className="text-sm">
            CPU: {config.data.cpu_cores} vCPUs · {config.data.cpu_type} · up to $
            {config.data.cpu_max_hourly_usd.toFixed(2)}/hour
          </p>
          <p className="text-sm">
            GPU: up to ${config.data.gpu_max_hourly_usd.toFixed(2)}/hour · automatic stop after{" "}
            {Math.round(config.data.stage_timeout_seconds / 60)} minutes per stage.
          </p>
          <p className="text-sm text-muted-foreground">
            Any region. Setup time is included in the limit. Storage and transfer charges are extra.
            The GPU is released before CPU processing starts.
          </p>
        </Card>
      )}
      <RecordingSelection key={projectId} projectId={projectId} canStart={blockers.length === 0} />
      <Card className="space-y-4 p-5">
        <h2 className="font-semibold">Prepare a recording by path</h2>
        <form
          className="space-y-3"
          onSubmit={(event) => {
            event.preventDefault();
            create.mutate({ source_uri: source, project_id: projectId, authorized_media: true });
          }}
        >
          <div className="space-y-1">
            <Label htmlFor="remote-source">Google Cloud Storage recording</Label>
            <Input
              id="remote-source"
              value={source}
              onChange={(event) => setSource(event.target.value)}
              placeholder="gs://voice-emotion/audio/recording.mp3"
              required
            />
          </div>
          <div className="space-y-1">
            <Label htmlFor="remote-project">Project</Label>
            <select
              id="remote-project"
              value={String(projectId)}
              onChange={(event) => setProject(event.target.value)}
              className="block rounded-md border bg-background p-2"
            >
              {config.data?.projects.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.name}
                </option>
              ))}
            </select>
          </div>
          <p className="text-sm text-muted-foreground">
            Use recordings you have permission to process. Preparing a job checks the source and
            saves its configuration; it does not start paid compute.
          </p>
          <Button type="submit" disabled={create.isPending || !source.trim() || !projectId}>
            {create.isPending ? "Preparing…" : "Prepare job"}
          </Button>
        </form>
        {create.error && (
          <p role="alert" className="text-sm text-destructive">
            {create.error.message}
          </p>
        )}
        {blockers.length > 0 && (
          <p role="status" className="text-sm text-muted-foreground">
            Setup needed before starting: {blockers.join(", ")}
          </p>
        )}
      </Card>
      {(jobs.error ?? config.error) && <p role="alert">{(jobs.error ?? config.error)?.message}</p>}
      {jobs.isPending && <p>Loading jobs…</p>}
      {jobs.data?.length === 0 && (
        <p className="text-muted-foreground">
          No remote jobs yet. Prepare a recording to see its progress here.
        </p>
      )}
      {jobs.data
        ?.filter((job) => !job.batch_parent)
        .map((job) => (
          <JobCard
            key={job.id}
            job={job}
            fetchedAt={jobs.dataUpdatedAt}
            canStart={config.isSuccess && blockers.length === 0}
          />
        ))}
    </section>
  );
}
