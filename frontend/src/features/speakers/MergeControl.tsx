import { MergeIcon } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { useMergeSpeaker, type SpeakerSummary } from "@/api/hooks";
import { SaveButton } from "@/components/SaveButton";
import { NativeSelect, NativeSelectOption } from "@/components/ui/native-select";
import { speakerName } from "@/lib/format";

type Props = { speaker: SpeakerSummary; others: SpeakerSummary[] };

/** "This voice is really that speaker": pick the other id, confirm, and the clips move over. */
export function MergeControl({ speaker, others }: Props) {
  const merge = useMergeSpeaker();
  const [into, setInto] = useState("");
  if (others.length === 0) return <span className="text-muted-foreground">—</span>;
  const target = others.find((o) => String(o.id) === into);

  function run() {
    if (!target) return;
    const n = speaker.clips;
    const ok = window.confirm(
      `${speakerName(speaker)} and ${speakerName(target)} are the same voice?\n\n` +
        `${n} clip${n === 1 ? "" : "s"} of ${speaker.key} move to ${target.key}, and ${speaker.key} disappears. ` +
        "Each clip keeps a revision, and later builds use the merged speaker.",
    );
    if (!ok) return;
    merge.mutate(
      { id: speaker.id, intoId: target.id },
      {
        onSuccess: (r) => {
          toast.success(`Merged into ${speakerName(r.into)}: ${r.clips_moved} clips moved`);
          setInto("");
        },
        onError: (e) => toast.error(`Not merged: ${e.message}`),
      },
    );
  }

  return (
    <div className="flex items-center gap-2">
      <NativeSelect
        aria-label={`Same voice as (for ${speaker.key})`}
        value={into}
        onChange={(e) => setInto(e.target.value)}
        className="h-8 w-44"
      >
        <NativeSelectOption value="">Same voice as…</NativeSelectOption>
        {others.map((o) => (
          <NativeSelectOption key={o.id} value={o.id}>
            {speakerName(o)}
            {o.name ? ` (${o.key})` : ""}
          </NativeSelectOption>
        ))}
      </NativeSelect>
      {target && (
        <SaveButton size="sm" variant="outline" saving={merge.isPending} onClick={run}>
          <MergeIcon aria-hidden /> Merge
        </SaveButton>
      )}
    </div>
  );
}
