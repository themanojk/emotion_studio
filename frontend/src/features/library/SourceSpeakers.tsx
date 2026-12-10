import { Dialog } from "radix-ui";
import { useState } from "react";
import { toast } from "sonner";

import { useSourceSpeakers, useSpeakers, type Source } from "@/api/hooks";
import { SaveButton } from "@/components/SaveButton";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

export function SourceSpeakers({ source }: { source: Source }) {
  const speakers = useSpeakers();
  const save = useSourceSpeakers();
  const [open, setOpen] = useState(false);
  const [selected, setSelected] = useState<number[]>([]);
  const [names, setNames] = useState("");
  const [error, setError] = useState<string | null>(null);
  const current = source.upload_speaker_ids ?? [];
  const label = current
    .map((id) => {
      const speaker = speakers.data?.find((s) => s.id === id);
      return speaker?.name || speaker?.key || "Unnamed speaker";
    })
    .join(", ");

  async function submit() {
    setError(null);
    try {
      await save.mutateAsync({
        sourceId: source.id,
        speaker_ids: selected,
        speaker_names: names
          .split(",")
          .map((name) => name.trim())
          .filter(Boolean),
      });
      toast.success("Recording speakers updated");
      setOpen(false);
    } catch (e) {
      setError((e as Error).message);
    }
  }

  return (
    <div className="min-w-40 space-y-2">
      <p className="max-w-64 text-sm">{label || "No speakers tagged"}</p>
      <Dialog.Root
        open={open}
        onOpenChange={(next) => {
          if (save.isPending) return;
          if (next) {
            setSelected(current);
            setNames("");
            setError(null);
          }
          setOpen(next);
        }}
      >
        <Dialog.Trigger asChild>
          <Button
            type="button"
            size="sm"
            variant="outline"
            aria-label={`Edit speakers for ${source.file_name}`}
          >
            Edit speakers
          </Button>
        </Dialog.Trigger>
        <Dialog.Portal>
          <Dialog.Overlay className="fixed inset-0 z-50 bg-black/50" />
          <Dialog.Content className="fixed left-1/2 top-1/2 z-50 max-h-[90dvh] w-[calc(100%-2rem)] max-w-lg -translate-x-1/2 -translate-y-1/2 overflow-y-auto rounded-xl border bg-background p-6 shadow-lg">
            <Dialog.Title className="text-lg font-semibold">Recording speakers</Dialog.Title>
            <Dialog.Description className="mb-4 text-sm text-muted-foreground">
              {source.file_name}. Add or remove participants here; existing clip reviews stay
              unchanged.
            </Dialog.Description>
            <form
              className="space-y-4"
              onSubmit={(event) => {
                event.preventDefault();
                void submit();
              }}
            >
              <fieldset disabled={save.isPending} className="space-y-3">
                <legend className="mb-2 text-sm font-medium">Select speakers</legend>
                <div className="max-h-56 space-y-2 overflow-y-auto">
                  {(speakers.data ?? []).map((speaker) => (
                    <label className="flex items-center gap-2 text-sm" key={speaker.id}>
                      <input
                        type="checkbox"
                        checked={selected.includes(speaker.id)}
                        onChange={(event) =>
                          setSelected((ids) =>
                            event.target.checked
                              ? [...ids, speaker.id]
                              : ids.filter((id) => id !== speaker.id),
                          )
                        }
                      />
                      {speaker.name || speaker.key}
                    </label>
                  ))}
                </div>
                {speakers.isError && (
                  <p role="alert">Could not load speakers. Try reopening this dialog.</p>
                )}
                <Button type="button" variant="outline" size="sm" onClick={() => setSelected([])}>
                  Remove all tags
                </Button>
                <div className="space-y-1">
                  <Label htmlFor={`source-speaker-names-${source.id}`}>
                    Add new names (comma-separated)
                  </Label>
                  <Input
                    id={`source-speaker-names-${source.id}`}
                    value={names}
                    onChange={(event) => setNames(event.target.value)}
                    maxLength={2000}
                  />
                </div>
              </fieldset>
              {error && (
                <p role="alert" className="text-sm text-destructive">
                  {error}
                </p>
              )}
              <div className="flex justify-end gap-2">
                <Dialog.Close asChild>
                  <Button type="button" variant="outline" disabled={save.isPending}>
                    Cancel
                  </Button>
                </Dialog.Close>
                <SaveButton type="submit" saving={save.isPending}>
                  Save speakers
                </SaveButton>
              </div>
            </form>
          </Dialog.Content>
        </Dialog.Portal>
      </Dialog.Root>
    </div>
  );
}
