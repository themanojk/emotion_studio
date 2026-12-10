import { UploadIcon } from "lucide-react";
import { Dialog } from "radix-ui";
import { useState } from "react";
import { useNavigate } from "react-router";
import { toast } from "sonner";

import { useSpeakers, useUpload } from "@/api/hooks";
import { SaveButton } from "@/components/SaveButton";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

const ACCEPT = ".wav,.mp3,.m4a,.flac,.ogg,.opus,.aac,.mp4,.webm,audio/*";

/** Pick one or more recordings and upload them: scanning starts only when requested. */
export function UploadButton() {
  const [open, setOpen] = useState(false);
  const [files, setFiles] = useState<File[]>([]);
  const [error, setError] = useState<string | null>(null);
  const upload = useUpload();
  const speakers = useSpeakers();
  const [origin, setOrigin] = useState("youtube");
  const [videoId, setVideoId] = useState("");
  const [speakersSelected, setSpeakersSelected] = useState<string[]>([]);
  const [speakerName, setSpeakerName] = useState("");
  const navigate = useNavigate();

  const [percent, setPercent] = useState<number | null>(null);
  const [progress, setProgress] = useState<string | null>(null);

  const canUpload = files.length > 0 && (origin !== "youtube" || !!videoId.trim());

  // one file opens its page; several are sent one after another and you stay in Library
  async function submit() {
    setError(null);
    setPercent(0);
    if (files.length === 0 || !canUpload) return;
    if (origin === "youtube" && files.length !== 1) {
      toast.error("Upload one YouTube recording at a time with its own video ID");
      return;
    }
    let last: number | null = null;
    let added = 0;
    for (const [i, file] of files.entries()) {
      if (files.length > 1) setProgress(`Uploading ${i + 1} of ${files.length}…`);
      setPercent(0);
      try {
        const r = await upload.mutateAsync({
          file,
          onProgress: setPercent,
          permission: true,
          youtube_video_id: origin === "youtube" ? videoId.trim() : undefined,
          evidence_ref: "Uploader confirmed existing permission for TTS training",
          speaker_ids: speakersSelected.map(Number),
          speaker_names: speakerName
            .split(",")
            .map((name) => name.trim())
            .filter(Boolean),
        });
        last = r.source.id;
        added += r.created ? 1 : 0;
        toast.success(
          r.created
            ? `${r.source.file_name} added${r.scan ? ": finding its laughs" : ""}`
            : `${r.source.file_name} is already in the library`,
        );
      } catch (e) {
        const message = `${file.name} not uploaded: ${(e as Error).message}`;
        setError(message);
        toast.error(message);
      }
    }
    setProgress(null);
    setPercent(null);
    if (added === files.length) {
      setOpen(false);
      setFiles([]);
      setVideoId("");
      setSpeakersSelected([]);
      setSpeakerName("");
    }
    if (files.length === 1 && last != null) void navigate(`/library/${last}`);
    else if (files.length > 1)
      toast.info(
        `${added} of ${files.length} recordings added; choose Find laughs to process them`,
      );
  }

  return (
    <Dialog.Root
      open={open}
      onOpenChange={(next) => {
        if (!upload.isPending && progress == null) setOpen(next);
      }}
    >
      <Dialog.Trigger asChild>
        <Button>
          <UploadIcon aria-hidden /> Upload recordings
        </Button>
      </Dialog.Trigger>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-50 bg-black/50" />
        <Dialog.Content className="fixed left-1/2 top-1/2 z-50 max-h-[90dvh] w-[calc(100%-2rem)] max-w-2xl -translate-x-1/2 -translate-y-1/2 overflow-y-auto rounded-xl border bg-background p-6 shadow-lg">
          <Dialog.Title className="text-lg font-semibold">Upload a recording</Dialog.Title>
          <Dialog.Description className="mb-4 text-sm text-muted-foreground">
            Choose your audio, identify its source, and tag the speakers before uploading.
          </Dialog.Description>
          <form
            className="space-y-4"
            onSubmit={(event) => {
              event.preventDefault();
              void submit();
            }}
          >
            <fieldset className="space-y-4" disabled={upload.isPending || progress != null}>
              <div className="space-y-1">
                <Label htmlFor="upload-file">Recordings to upload</Label>
                <Input
                  id="upload-file"
                  type="file"
                  accept={ACCEPT}
                  multiple={origin !== "youtube"}
                  onChange={(event) => {
                    setFiles(Array.from(event.target.files ?? []));
                    setError(null);
                  }}
                />
              </div>
              <div className="grid gap-3 sm:grid-cols-2">
                <div className="space-y-1">
                  <Label htmlFor="upload-origin">Recording source</Label>
                  <select
                    id="upload-origin"
                    className="w-full rounded-md border bg-background p-2 text-sm"
                    value={origin}
                    onChange={(e) => setOrigin(e.target.value)}
                  >
                    <option value="youtube">Audio from YouTube</option>
                    <option value="other">Other authorized recording</option>
                  </select>
                </div>
                {origin === "youtube" && (
                  <div className="space-y-1">
                    <Label htmlFor="upload-video">YouTube video ID or URL</Label>
                    <Input
                      id="upload-video"
                      value={videoId}
                      onChange={(e) => setVideoId(e.target.value)}
                      maxLength={2048}
                      placeholder="Original video ID or URL"
                    />
                    <p className="text-xs text-muted-foreground">
                      One complete recording per video. Already uploaded videos are rejected.
                    </p>
                  </div>
                )}
                <div className="space-y-1">
                  <Label htmlFor="upload-speaker">Speakers (optional)</Label>
                  <select
                    id="upload-speaker"
                    className="w-full rounded-md border bg-background p-2 text-sm"
                    multiple
                    value={speakersSelected}
                    onChange={(e) =>
                      setSpeakersSelected(
                        Array.from(e.target.selectedOptions, (option) => option.value),
                      )
                    }
                  >
                    {(speakers.data ?? []).map((s) => (
                      <option key={s.id} value={s.id}>
                        {s.name || s.key}
                      </option>
                    ))}
                  </select>
                  <p className="text-xs text-muted-foreground">
                    Select everyone in this recording. Hold Command on Mac or Control on Windows to
                    select several. Each clip’s speaker still needs review.
                  </p>
                  {speakers.isError && (
                    <p role="status" className="text-xs text-destructive">
                      Existing speakers could not be loaded.
                    </p>
                  )}
                </div>
                <div className="space-y-1">
                  <Label htmlFor="upload-speaker-name">
                    Add new speakers (comma-separated names)
                  </Label>
                  <Input
                    id="upload-speaker-name"
                    value={speakerName}
                    onChange={(e) => setSpeakerName(e.target.value)}
                    maxLength={2000}
                  />
                </div>
              </div>
            </fieldset>
            {upload.isPending && (
              <div className="space-y-1" role="status" aria-live="polite">
                <progress
                  className="h-2 w-full"
                  value={percent === 100 ? undefined : (percent ?? undefined)}
                  max={100}
                  aria-label={
                    percent === 100
                      ? "Checking audio and saving to cloud"
                      : "Transfer to app progress"
                  }
                />
                <p className="text-sm text-muted-foreground">
                  {percent === 100
                    ? "Transfer to app complete. Checking audio and saving to cloud storage…"
                    : percent == null
                      ? "Uploading audio…"
                      : `Transfer to app: ${percent}%`}
                </p>
              </div>
            )}
            {error && (
              <p role="alert" className="text-sm text-destructive">
                {error}
              </p>
            )}
            <div className="flex justify-end gap-2">
              <Dialog.Close asChild>
                <Button
                  type="button"
                  variant="outline"
                  disabled={upload.isPending || progress != null}
                >
                  Cancel
                </Button>
              </Dialog.Close>
              <SaveButton
                type="submit"
                disabled={!canUpload}
                saving={progress != null || upload.isPending}
              >
                <UploadIcon aria-hidden />{" "}
                {progress ?? (upload.isPending ? "Uploading…" : "Upload")}
              </SaveButton>
            </div>
          </form>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
