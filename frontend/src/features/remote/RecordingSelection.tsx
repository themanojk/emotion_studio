import { useState } from "react";

import {
  useCreateRemoteJob,
  useCreateRemoteBatch,
  useRemoteJobAction,
  useRemoteRecordings,
  useReprocessRemoteJob,
} from "@/api/hooks";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";

const LABELS: Record<string, string> = {
  analyzed: "GPU done · waiting for CPU",
  finishing: "CPU done · verifying results",
  batched: "In shared batch",
  new: "Not processed",
  draft: "Ready",
  queued: "Queued",
  launching: "Starting",
  running: "Processing",
  cleaning_up: "Finishing",
  completed: "Processed",
  failed: "Failed · retry available",
  cancelled: "Stopped · resume available",
  reconciling: "Checking compute",
  cancelling: "Stopping",
};
const ELIGIBLE = new Set(["new", "draft", "failed", "cancelled"]);

export function RecordingSelection({
  projectId,
  canStart,
}: {
  projectId: number;
  canStart: boolean;
}) {
  const recordings = useRemoteRecordings(projectId);
  const create = useCreateRemoteJob();
  const action = useRemoteJobAction();
  const batch = useCreateRemoteBatch();
  const reprocess = useReprocessRemoteJob();
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const items = recordings.data ?? [];
  const eligible = items.filter(
    (item) =>
      (ELIGIBLE.has(item.status) && !item.batch_parent) ||
      (item.status === "completed" && !!item.job_id),
  );
  const chosen = eligible.filter((item) => selected.has(item.uri));

  async function submit(start: boolean) {
    setBusy(true);
    setError("");
    setNotice("");
    let count = 0;
    try {
      const ids: string[] = [];
      for (const item of chosen) {
        const id =
          item.status === "completed" && item.job_id
            ? (await reprocess.mutateAsync(item.job_id)).id
            : (item.job_id ??
              (
                await create.mutateAsync({
                  source_uri: item.uri,
                  project_id: projectId,
                  authorized_media: true,
                })
              ).id);
        ids.push(id);
        count += 1;
        setNotice(`${count} of ${chosen.length} recordings prepared.`);
      }
      const prepared = await batch.mutateAsync(ids);
      if (start) await action.mutateAsync({ id: prepared.id, action: "start" });
      setNotice(
        `${ids.length} recordings in one shared batch. ${start ? "Queued for paid processing." : "Prepared; no compute started."}`,
      );
      setSelected(new Set());
      await recordings.refetch();
    } catch (caught) {
      setError(
        `${count} recordings prepared. ${caught instanceof Error ? caught.message : "Request failed"}`,
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card className="space-y-4 p-5">
      <h2 className="font-semibold">Select recordings</h2>
      <p className="text-sm text-muted-foreground">
        Select multiple recordings from the configured cloud input folder. One GPU pod processes all
        selected recordings, then shuts down. One CPU pod then cuts, transcribes, and uploads all
        recordings. Setup runs once per stage. You can also select recordings tagged Processed;
        preparing them creates a new reprocess draft and preserves their existing results.
      </p>
      {recordings.isPending && <p>Loading recordings…</p>}
      {recordings.error && <p role="alert">{recordings.error.message}</p>}
      {!recordings.isPending && items.length === 0 && (
        <p>
          No recordings in the input folder. You can still prepare a recording by its storage path
          below.
        </p>
      )}
      {items.length > 0 && (
        <>
          <Button
            variant="outline"
            disabled={busy}
            onClick={() => setSelected(new Set(eligible.map((item) => item.uri)))}
          >
            Select eligible recordings
          </Button>
          <div className="max-h-96 overflow-auto rounded-md border">
            {items.map((item) => (
              <div key={item.uri} className="flex items-start gap-3 border-b p-3 last:border-0">
                <input
                  type="checkbox"
                  aria-label={`Select ${item.file_name}`}
                  checked={selected.has(item.uri) && eligible.includes(item)}
                  disabled={busy || !eligible.includes(item)}
                  onChange={(event) => {
                    const next = new Set(selected);
                    if (event.target.checked) next.add(item.uri);
                    else next.delete(item.uri);
                    setSelected(next);
                  }}
                />
                <div className="min-w-0 flex-1 space-y-1">
                  <p className="break-words text-sm font-medium">{item.file_name}</p>
                  <p className="text-sm">
                    <span className="rounded border px-2 py-0.5">
                      {LABELS[item.status] ?? item.status}
                    </span>{" "}
                    · {(item.size_bytes / 1_000_000).toFixed(1)} MB
                  </p>
                  {item.output_uri && (
                    <a
                      className="text-sm underline"
                      href={`https://console.cloud.google.com/storage/browser/${item.output_uri.slice(5).split("/").map(encodeURIComponent).join("/")}`}
                      target="_blank"
                      rel="noreferrer"
                    >
                      Open results folder
                    </a>
                  )}
                </div>
                {item.status === "completed" && item.job_id && (
                  <Button
                    variant="outline"
                    disabled={busy || reprocess.isPending}
                    onClick={() => {
                      if (item.job_id)
                        reprocess.mutate(item.job_id, {
                          onSuccess: () =>
                            setNotice(
                              "Reprocess draft prepared. Existing results are preserved; select the recording to queue a new paid run.",
                            ),
                        });
                    }}
                  >
                    Prepare reprocess
                  </Button>
                )}
              </div>
            ))}
          </div>
          <div className="flex flex-wrap gap-2">
            <Button
              variant="outline"
              disabled={busy || chosen.length === 0}
              onClick={() => {
                void submit(false);
              }}
            >
              Prepare selected ({chosen.length})
            </Button>
            <Button
              disabled={busy || !canStart || chosen.length === 0}
              onClick={() => {
                void submit(true);
              }}
            >
              Start shared paid batch ({chosen.length})
            </Button>
          </div>
          <p className="text-xs text-muted-foreground">
            Starting authorizes one shared GPU stage and one shared CPU stage at the limits above.
            The automatic time limit applies to each whole stage, not to each recording. Preparing
            alone starts no compute. Each recording has its own results folder.
          </p>
        </>
      )}
      {notice && (
        <p role="status" className="text-sm">
          {notice}
        </p>
      )}
      {(error || reprocess.error) && <p role="alert">{error || reprocess.error?.message}</p>}
    </Card>
  );
}
