import { trainingDuration } from "./trainingDuration";
import { TrainingPagination } from "./TrainingPagination";
import { useState } from "react";
import {
  useEvaluateCheckpoints,
  useTrainingCapabilities,
  useTrainingCheckpoints,
} from "@/api/hooks";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Label } from "@/components/ui/label";

export function CheckpointPanel({ projectId }: { projectId: number }) {
  const [requestedPage, setPage] = useState(1);
  const catalog = useTrainingCheckpoints(projectId),
    caps = useTrainingCapabilities(),
    evaluate = useEvaluateCheckpoints();
  const [selected, setSelected] = useState<string[]>([]),
    [environment, setEnvironment] = useState<"cloud" | "local">("cloud"),
    [text, setText] = useState("");
  const available =
    environment === "local" ? caps.data?.local_available : caps.data?.cloud_available;
  const entries = catalog.data ?? [];
  const page = Math.min(requestedPage, Math.max(1, Math.ceil(entries.length / 12)));
  return (
    <section className="space-y-4" aria-labelledby="checkpoint-title">
      <h2 id="checkpoint-title" className="text-xl font-semibold">
        Checkpoint library ({entries.length})
      </h2>
      <p className="text-sm text-muted-foreground">
        Select up to eight checkpoints of the same voice to compare with identical text and
        reference audio. Testing generates speech; it does not train again.
      </p>
      {catalog.error && <p role="alert">{catalog.error.message}</p>}
      {catalog.isPending && <p role="status">Loading checkpoints…</p>}
      {catalog.data?.length === 0 && (
        <p>
          No registered checkpoints yet. Verified checkpoints appear here as training saves them.
        </p>
      )}
      <div className="grid gap-3 lg:grid-cols-2">
        {entries.slice((page - 1) * 12, page * 12).map((c) => (
          <Card key={c.id} className="gap-2 p-4">
            <label className="flex items-center gap-2 font-medium">
              <input
                type="checkbox"
                checked={selected.includes(c.id)}
                disabled={!selected.includes(c.id) && selected.length >= 8}
                onChange={(e) =>
                  setSelected(
                    e.target.checked ? [...selected, c.id] : selected.filter((id) => id !== c.id),
                  )
                }
              />
              {c.speaker_name} · {c.counter_label} {c.update}
            </label>
            <p className="text-sm">{c.recording_names.join(", ")}</p>
            <p className="text-xs text-muted-foreground">
              {c.clip_count} input clips · {trainingDuration(c.audio_seconds)} · {c.base_model} ·{" "}
              {c.verified ? "Verified" : "Verification pending"} ·{" "}
              {c.optimizer_available ? "Optimizer saved" : "Weights only"}
            </p>
            <details className="text-xs">
              <summary className="cursor-pointer">Checkpoint contents and storage</summary>
              <p className="break-all pt-2">{c.adapter_uri}</p>
              <p>
                Adapter weights require the pinned base model. Input counts describe the selected
                dataset; the saved counter shows training progress.
              </p>
            </details>
          </Card>
        ))}
      </div>
      <TrainingPagination
        name="Checkpoints"
        total={entries.length}
        page={page}
        size={12}
        onChange={setPage}
      />
      <p className="text-sm text-muted-foreground">
        {selected.length} of 8 checkpoints selected across all pages.
      </p>
      <form
        className="space-y-3 rounded-lg border p-4"
        onSubmit={(e) => {
          e.preventDefault();
          evaluate.mutate({ checkpoint_ids: selected, environment, texts: [text] });
        }}
      >
        <Label htmlFor="checkpoint-text">Text for every selected checkpoint</Label>
        <textarea
          id="checkpoint-text"
          required
          maxLength={500}
          value={text}
          onChange={(e) => setText(e.target.value)}
          className="min-h-24 w-full rounded-md border bg-background p-3"
        />
        <div className="flex flex-wrap items-center gap-3">
          <Label htmlFor="checkpoint-environment">Run on</Label>
          <select
            id="checkpoint-environment"
            value={environment}
            onChange={(e) => setEnvironment(e.target.value === "local" ? "local" : "cloud")}
            className="rounded-md border bg-background px-3 py-2"
          >
            <option value="cloud">Cloud GPU · paid</option>
            <option value="local">This computer · CPU</option>
          </select>
          <Button disabled={!available || !selected.length || !text.trim() || evaluate.isPending}>
            {evaluate.isPending
              ? "Queuing…"
              : environment === "cloud"
                ? "Start paid checkpoint test"
                : "Start local checkpoint test"}
          </Button>
        </div>
        {!available && (
          <p role="status" className="text-sm">
            {environment === "local" ? caps.data?.local_reason : caps.data?.cloud_reason}
          </p>
        )}
        <p className="text-xs text-muted-foreground">
          Local inference downloads the pinned base model and can use several gigabytes of RAM.
          Cloud compute is released after results are saved.
        </p>
        {evaluate.error && <p role="alert">{evaluate.error.message}</p>}
        {evaluate.isSuccess && (
          <p role="status">Test queued. Follow its samples in Training and test runs below.</p>
        )}
      </form>
    </section>
  );
}
