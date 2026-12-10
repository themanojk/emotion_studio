import { UploadIcon } from "lucide-react";
import { useRef } from "react";
import { useNavigate } from "react-router";
import { toast } from "sonner";

import { useUpload } from "@/api/hooks";
import { SaveButton } from "@/components/SaveButton";

const ACCEPT = ".wav,.mp3,.m4a,.flac,.ogg,.opus,.aac,.mp4,.webm,audio/*";

/** Pick a recording, upload it, and open its page: its scan for laughter starts by itself. */
export function UploadButton() {
  const input = useRef<HTMLInputElement>(null);
  const upload = useUpload();
  const navigate = useNavigate();

  function onFile(file: File | undefined) {
    if (!file) return;
    upload.mutate(file, {
      onSuccess: (r) => {
        toast.success(
          r.created
            ? `${r.source.file_name} added${r.scan ? ": finding its laughs" : ""}`
            : `${r.source.file_name} is already in the library`,
        );
        void navigate(`/library/${r.source.id}`);
      },
      onError: (e) => toast.error(`Not uploaded: ${e.message}`),
    });
    if (input.current) input.current.value = "";
  }

  return (
    <>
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
    </>
  );
}
