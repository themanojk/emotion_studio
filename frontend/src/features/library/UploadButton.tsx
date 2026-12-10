import { UploadIcon } from "lucide-react";
import { useRef, useState } from "react";
import { useNavigate } from "react-router";
import { toast } from "sonner";

import { useUpload } from "@/api/hooks";
import { SaveButton } from "@/components/SaveButton";
import { Checkbox } from "@/components/ui/checkbox";
import { Label } from "@/components/ui/label";

const PERMISSION_KEY = "emotion-clips:upload-permission";

const ACCEPT = ".wav,.mp3,.m4a,.flac,.ogg,.opus,.aac,.mp4,.webm,audio/*";

/** Pick one or more recordings and upload them: each one's scan for laughter starts by itself. */
export function UploadButton() {
  const input = useRef<HTMLInputElement>(null);
  const upload = useUpload();
  const navigate = useNavigate();
  // remembered: someone uploading their own recordings ticks it once
  const [permission, setPermission] = useState(
    () => localStorage.getItem(PERMISSION_KEY) === "true",
  );

  const [progress, setProgress] = useState<string | null>(null);

  // one file opens its page; several are sent one after another and you stay in Library
  async function onFiles(list: FileList | null) {
    const files = Array.from(list ?? []);
    if (input.current) input.current.value = "";
    if (files.length === 0) return;
    let last: number | null = null;
    let added = 0;
    for (const [i, file] of files.entries()) {
      if (files.length > 1) setProgress(`Uploading ${i + 1} of ${files.length}…`);
      try {
        const r = await upload.mutateAsync({ file, permission });
        last = r.source.id;
        added += r.created ? 1 : 0;
        toast.success(
          r.created
            ? `${r.source.file_name} added${r.scan ? ": finding its laughs" : ""}`
            : `${r.source.file_name} is already in the library`,
        );
      } catch (e) {
        toast.error(`${file.name} not uploaded: ${(e as Error).message}`);
      }
    }
    setProgress(null);
    if (files.length === 1 && last != null) void navigate(`/library/${last}`);
    else if (files.length > 1)
      toast.info(`${added} of ${files.length} recordings added; their scans run one after another`);
  }

  return (
    <div className="flex flex-wrap items-center gap-3">
      <div className="flex items-center gap-2">
        <Checkbox
          id="upload-permission"
          checked={permission}
          onCheckedChange={(v) => {
            setPermission(v === true);
            localStorage.setItem(PERMISSION_KEY, String(v === true));
          }}
        />
        <Label htmlFor="upload-permission" className="text-sm font-normal">
          I have permission to use what I upload for TTS training
        </Label>
      </div>
      <input
        ref={input}
        type="file"
        accept={ACCEPT}
        className="sr-only"
        tabIndex={-1}
        aria-label="Recordings to upload"
        multiple
        onChange={(e) => void onFiles(e.target.files)}
      />
      <SaveButton
        saving={progress != null || upload.isPending}
        onClick={() => input.current?.click()}
      >
        <UploadIcon aria-hidden />{" "}
        {progress ?? (upload.isPending ? "Uploading…" : "Upload recordings")}
      </SaveButton>
    </div>
  );
}
