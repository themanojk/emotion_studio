import { useState } from "react";
import { useNavigate } from "react-router";
import { toast } from "sonner";

import { useYouTubeImport } from "@/api/hooks";
import { SaveButton } from "@/components/SaveButton";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

export function YouTubeImport() {
  const upload = useYouTubeImport();
  const navigate = useNavigate();
  const [url, setUrl] = useState("");
  const [evidence, setEvidence] = useState("");
  const [permission, setPermission] = useState(false);

  async function submit() {
    try {
      const result = await upload.mutateAsync({ url, evidence_ref: evidence, permission });
      toast.success(result.created ? "Recording imported" : "Reusing the existing recording");
      void navigate(`/library/${result.source.id}`);
    } catch (error) {
      toast.error((error as Error).message);
    }
  }

  return (
    <form
      className="space-y-3 rounded-lg border p-4"
      onSubmit={(event) => {
        event.preventDefault();
        void submit();
      }}
    >
      <Label htmlFor="youtube-url">Import a YouTube recording</Label>
      <Input
        id="youtube-url"
        value={url}
        onChange={(event) => setUrl(event.target.value)}
        placeholder="YouTube video URL or video ID"
        required
        maxLength={2048}
      />
      <Label htmlFor="youtube-evidence">Permission record reference</Label>
      <Input
        id="youtube-evidence"
        value={evidence}
        onChange={(event) => setEvidence(event.target.value)}
        placeholder="Licence or consent record reference"
        required
        maxLength={300}
      />
      <div className="flex items-center gap-2">
        <Checkbox
          id="youtube-permission"
          checked={permission}
          onCheckedChange={(value) => setPermission(value === true)}
        />
        <Label htmlFor="youtube-permission">
          I have permission to download this recording and use it for TTS training
        </Label>
      </div>
      <SaveButton
        type="submit"
        saving={upload.isPending}
        disabled={!permission || !url.trim() || !evidence.trim()}
      >
        {upload.isPending ? "Importing recording…" : "Import recording"}
      </SaveButton>
    </form>
  );
}
