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

/** Pick a recording, upload it, and open its page: its scan for laughter starts by itself. */
export function UploadButton() {
  const input = useRef<HTMLInputElement>(null);
  const upload = useUpload();
  const navigate = useNavigate();
  // remembered: someone uploading their own recordings ticks it once
  const [permission, setPermission] = useState(
    () => localStorage.getItem(PERMISSION_KEY) === "true",
  );

  function onFile(file: File | undefined) {
    if (!file) return;
    upload.mutate(
      { file, permission },
      {
        onSuccess: (r) => {
          toast.success(
            r.created
              ? `${r.source.file_name} added${r.scan ? ": finding its laughs" : ""}`
              : `${r.source.file_name} is already in the library`,
          );
          void navigate(`/library/${r.source.id}`);
        },
        onError: (e) => toast.error(`Not uploaded: ${e.message}`),
      },
    );
    if (input.current) input.current.value = "";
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
        aria-label="Recording to upload"
        onChange={(e) => onFile(e.target.files?.[0])}
      />
      <SaveButton saving={upload.isPending} onClick={() => input.current?.click()}>
        <UploadIcon aria-hidden /> {upload.isPending ? "Uploading…" : "Upload recording"}
      </SaveButton>
    </div>
  );
}
