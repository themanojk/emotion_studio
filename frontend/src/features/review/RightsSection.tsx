import { useState } from "react";

import { toast } from "sonner";

import { useRecordingRights, type ClipDetail } from "@/api/hooks";
import { SaveButton } from "@/components/SaveButton";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NativeSelect, NativeSelectOption } from "@/components/ui/native-select";

import { SaveStatus } from "./SaveStatus";
import { Section } from "./Section";

type Props = { clip: ClipDetail; onReload: () => void };
type RightsStatus = ClipDetail["record"]["rights"]["status"];

/** Permission to use this audio: status, where the evidence is, the permitted use and expiry.
 * Rights belong to the recording, so saving applies them to every clip cut from it. */
export function RightsSection({ clip, onReload }: Props) {
  const r = clip.record.rights;
  const [status, setStatus] = useState<RightsStatus>(r.status);
  const [evidence, setEvidence] = useState(r.evidence_ref ?? "");
  const [scope, setScope] = useState(r.permitted_scope ?? "");
  const [expiry, setExpiry] = useState(r.expiry ?? "");
  const save = useRecordingRights(clip.id);
  const id = (name: string) => `rights-${name}-${clip.id}`;

  return (
    <Section
      title="Rights"
      id="rights-title"
      description={`Permission for the whole recording: saving applies it to every clip of ${clip.record.source.file_name ?? "this recording"}.`}
    >
      <div className="grid gap-3 sm:grid-cols-2">
        <div className="grid gap-1.5">
          <Label htmlFor={id("status")}>Status</Label>
          <NativeSelect
            id={id("status")}
            className="w-full"
            value={status}
            onChange={(e) => setStatus(e.target.value as RightsStatus)}
          >
            <NativeSelectOption value="pending">Pending</NativeSelectOption>
            <NativeSelectOption value="approved">Approved</NativeSelectOption>
            <NativeSelectOption value="rejected">Rejected</NativeSelectOption>
          </NativeSelect>
        </div>
        <div className="grid gap-1.5">
          <Label htmlFor={id("expiry")}>Expiry</Label>
          <Input
            id={id("expiry")}
            type="date"
            value={expiry}
            onChange={(e) => setExpiry(e.target.value)}
          />
        </div>
        <div className="grid gap-1.5 sm:col-span-2">
          <Label htmlFor={id("evidence")}>Evidence reference</Label>
          <Input
            id={id("evidence")}
            placeholder="Permission record ID, never a private path"
            value={evidence}
            onChange={(e) => setEvidence(e.target.value)}
          />
        </div>
        <div className="grid gap-1.5 sm:col-span-2">
          <Label htmlFor={id("scope")}>Permitted use / scope</Label>
          <Input id={id("scope")} value={scope} onChange={(e) => setScope(e.target.value)} />
        </div>
      </div>
      <div className="flex flex-wrap items-center gap-3">
        <SaveButton
          saving={save.isPending}
          onClick={() =>
            save.mutate(
              {
                revision: clip.record.review.revision,
                status,
                evidence_ref: evidence.trim() || null,
                permitted_scope: scope.trim() || null,
                expiry: expiry || null,
              },
              {
                onSuccess: (r) =>
                  toast.success(
                    r.clips_changed === 1
                      ? "Rights saved on 1 clip of this recording"
                      : `Rights saved on ${r.clips_changed} clips of this recording`,
                  ),
              },
            )
          }
        >
          Save for the recording
        </SaveButton>
        <SaveStatus
          what="Rights"
          error={save.error}
          isSuccess={false}
          submittedAt={save.submittedAt}
          onReload={onReload}
        />
      </div>
    </Section>
  );
}
