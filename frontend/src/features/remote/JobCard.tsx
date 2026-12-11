import { CpuIcon, ServerIcon } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { type RemoteJob, useRemoteJobAction } from "@/api/hooks";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { RemoteStatus } from "./RemoteStatus";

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

export function JobCard({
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
  const isAllocated = (status: string) =>
    status === "allocated" || status === "complete · releasing compute";
  const gpuSeconds =
    job.gpu_seconds +
    (!terminal && job.stage === "gpu" && isAllocated(job.gpu_status) ? sinceFetch : 0);
  const cpuSeconds =
    job.cpu_seconds +
    (!terminal && job.stage === "cpu" && isAllocated(job.cpu_status) ? sinceFetch : 0);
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
    <Card className="min-w-0 gap-4 border-t-4 border-t-primary/60 p-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 flex-1">
          <h2 className="break-words font-semibold">{filename}</h2>
          {progress.current_recording && (
            <p className="text-sm">
              Current: {progress.current_recording} · {progress.batch_completed ?? 0} of{" "}
              {progress.batch_total ?? job.recording_count} recordings finished in this stage
            </p>
          )}
          <div className="mt-2 flex flex-wrap items-center gap-2">
            <RemoteStatus status={job.status} label={STATUS[job.status] ?? job.status} />
            <span className="text-xs text-muted-foreground">{job.stage.toUpperCase()} stage</span>
          </div>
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
      <div className="space-y-2 rounded-lg border border-primary/20 bg-primary/5 p-3">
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
      <dl className="grid grid-cols-2 gap-3">
        <div className="rounded-lg border bg-muted/30 p-3">
          <dt className="text-sm text-muted-foreground">GPU allocation time</dt>
          <dd className="font-medium tabular-nums">{duration(gpuSeconds)}</dd>
        </div>
        <div className="rounded-lg border bg-muted/30 p-3">
          <dt className="text-sm text-muted-foreground">CPU allocation time</dt>
          <dd className="font-medium tabular-nums">{duration(cpuSeconds)}</dd>
        </div>
        <div className="rounded-lg border bg-muted/30 p-3">
          <dt className="text-sm text-muted-foreground">Recording duration</dt>
          <dd>
            {progress.duration_ms == null
              ? "Pending analysis"
              : duration(progress.duration_ms / 1000)}
          </dd>
        </div>
        <div className="rounded-lg border bg-muted/30 p-3">
          <dt className="text-sm text-muted-foreground">Transcribed audio</dt>
          <dd>
            {progress.processed_audio_ms == null
              ? "Pending transcription"
              : duration(progress.processed_audio_ms / 1000)}
          </dd>
        </div>
      </dl>
      <div className="space-y-2">
        <h3 className="font-medium">Step history and durations</h3>
        {job.timeline?.length ? (
          <div
            className="max-h-56 overflow-auto rounded-lg border"
            role="region"
            aria-label="Step history and durations"
            // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- A bounded scroll region must be keyboard-focusable for arrow-key scrolling.
            tabIndex={0}
          >
            <table className="w-full text-left text-sm">
              <thead className="sticky top-0 bg-card">
                <tr>
                  <th className="px-3 py-2">Stage / attempt</th>
                  <th>Step</th>
                  <th>Status</th>
                  <th>Duration</th>
                </tr>
              </thead>
              <tbody>
                {[...job.timeline]
                  .sort((a, b) => Date.parse(b.started_at) - Date.parse(a.started_at))
                  .map((item, index) => (
                    <tr key={`${item.stage}-${item.attempt}-${index}`} className="border-t">
                      <td className="px-3 py-2">
                        {item.stage.toUpperCase()} / {item.attempt}
                      </td>
                      <td>{stepLabel(item.name)}</td>
                      <td>
                        <RemoteStatus status={item.status} label={item.status} />
                      </td>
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
        <p className="text-xs text-muted-foreground">
          Newest steps first. Live durations update every second.
        </p>
        {!terminal && job.auto_stop_at && (
          <p className="text-sm">
            Automatic compute stop: {new Date(job.auto_stop_at).toLocaleTimeString()}
          </p>
        )}
      </div>
      <div className="grid gap-3 sm:grid-cols-2">
        <div className="min-w-0 space-y-2 rounded-lg border bg-muted/20 p-3">
          <p className="flex items-center gap-2 font-medium">
            <CpuIcon className="size-4" aria-hidden />
            GPU · {job.gpu_status}
          </p>
          <p className="text-sm text-muted-foreground">
            {job.gpu_type ?? "Waiting for allocation"}
          </p>
        </div>
        <div className="min-w-0 space-y-2 rounded-lg border bg-muted/20 p-3">
          <p className="flex items-center gap-2 font-medium">
            <ServerIcon className="size-4" aria-hidden />
            CPU · {job.cpu_status}
          </p>
          <p className="text-sm text-muted-foreground">
            {job.allocated_cpu_cores || 0} cores allocated ·{" "}
            {terminal ? 0 : progress.active_workers || 0} workers with assigned clips
          </p>
          <p className="text-sm">Worker limit: {job.configured_cpu_workers}</p>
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
        <dl className="mt-3 grid gap-3 break-words text-muted-foreground sm:grid-cols-2">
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
            <dd className="break-all">{job.output_uri}</dd>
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
