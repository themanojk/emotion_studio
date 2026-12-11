import { trainingDuration } from "./trainingDuration";
import { useEffect, useState } from "react";
import { type TrainingJob, useTrainingAction } from "@/api/hooks";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { RemoteStatus } from "./RemoteStatus";

export function TrainingRunCard({
  job,
  onOpenProgress,
}: {
  job: TrainingJob;
  onOpenProgress?: () => void;
}) {
  const action = useTrainingAction();
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);
  const elapsed = job.started_at
    ? Math.max(
        0,
        Math.floor(
          ((job.ended_at ? Date.parse(job.ended_at) : now) - Date.parse(job.started_at)) / 1000,
        ),
      )
    : null;
  const references = job.speaker_references?.length
    ? job.speaker_references
    : job.reference_clip_id
      ? [
          {
            speaker_name: job.speaker_name,
            reference_clip_id: job.reference_clip_id,
            reference_text: job.reference_text,
          },
        ]
      : [];
  const done = ["completed", "failed", "cancelled", "stopped"].includes(job.status);
  return (
    <Card className="gap-3 p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="font-semibold">
          {job.speaker_name} · {job.kind === "evaluation" ? "Checkpoint comparison" : "Training"}
        </h3>
        <RemoteStatus status={job.status} label={job.status.replaceAll("_", " ")} />
      </div>
      <p className="text-sm text-muted-foreground">{job.recording_names.join(", ")}</p>
      {!!job.speakers?.length && (
        <p className="text-xs text-muted-foreground">
          {job.speakers.map((voice) => `${voice.name}: ${voice.eligible_clips} clips`).join(" · ")}
        </p>
      )}
      <div className="grid grid-cols-3 gap-2 text-sm">
        <span>{job.clip_count} input clips</span>
        <span>{trainingDuration(job.audio_seconds)} audio</span>
        <span>{job.environment === "local" ? "Local CPU" : (job.gpu_type ?? "Cloud GPU")}</span>
      </div>
      <p role="status" className="text-sm">
        {job.step}
        {elapsed !== null ? ` · ${Math.floor(elapsed / 60)}m ${elapsed % 60}s` : ""}
      </p>
      {job.total != null && job.total > 0 && (
        <>
          <progress
            className="w-full"
            aria-label="Training progress"
            value={job.completed ?? 0}
            max={job.total}
          />
          <p className="text-xs">
            {job.completed ?? 0} / {job.total} in this step · {job.updates} weight updates
          </p>
        </>
      )}
      {job.status === "ready" && references.length > 0 && (
        <details className="space-y-2 text-sm">
          <summary className="cursor-pointer">Check speaker references before starting</summary>
          {references.map((reference) => (
            <div key={reference.reference_clip_id} className="space-y-2">
              <p className="font-medium">{reference.speaker_name}</p>
              <p>{reference.reference_text}</p>
              <audio
                controls
                preload="none"
                aria-label={`Training reference: ${reference.speaker_name}`}
                src={`/api/v1/clips/${reference.reference_clip_id}/audio?kind=wav`}
              >
                <track kind="captions" />
              </audio>
            </div>
          ))}
        </details>
      )}
      {job.error && (
        <p role="alert" className="text-sm text-destructive">
          {job.error}
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        {onOpenProgress && (
          <Button variant="outline" onClick={onOpenProgress}>
            View training progress
          </Button>
        )}
        {job.status === "ready" && (
          <Button
            disabled={action.isPending}
            onClick={() =>
              action.mutate({ id: job.id, action: "start" }, { onSuccess: onOpenProgress })
            }
          >
            Start paid training
          </Button>
        )}
        {!done && (
          <Button
            variant="outline"
            disabled={action.isPending || job.status === "cancelling"}
            onClick={() => action.mutate({ id: job.id, action: "cancel" })}
          >
            Stop and release
          </Button>
        )}
        {done && job.can_resume && job.output_uri && (
          <Button
            variant="outline"
            disabled={action.isPending}
            onClick={() => action.mutate({ id: job.id, action: "resume" })}
          >
            Prepare checkpoint resume
          </Button>
        )}
      </div>
      {action.error && <p role="alert">{action.error.message}</p>}
      {job.samples.length > 0 && (
        <div className="grid gap-3 md:grid-cols-2">
          {job.samples.map((sample) => (
            <div key={sample.index} className="space-y-2 rounded border p-3">
              <p className="text-sm font-medium">
                {sample.label} · {sample.duration_seconds.toFixed(1)} seconds
              </p>
              <p className="text-xs text-muted-foreground">{sample.text}</p>
              <audio
                aria-label={sample.label}
                controls
                preload="none"
                className="w-full"
                src={`/api/v1/training/jobs/${job.id}/samples/${sample.index}`}
              >
                <track kind="captions" />
              </audio>
            </div>
          ))}
        </div>
      )}
      {job.output_uri && (
        <details className="text-xs">
          <summary className="cursor-pointer">Result storage folder</summary>
          <p className="break-all pt-2">{job.output_uri}</p>
        </details>
      )}
    </Card>
  );
}
