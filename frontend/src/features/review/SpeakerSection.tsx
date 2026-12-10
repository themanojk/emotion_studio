import { CheckIcon, UserIcon } from "lucide-react";
import { useState } from "react";

import { useClipEdit, type ClipDetail } from "@/api/hooks";
import { SaveButton } from "@/components/SaveButton";
import { Badge } from "@/components/ui/badge";
import { Label } from "@/components/ui/label";
import { NativeSelect, NativeSelectOption } from "@/components/ui/native-select";

import { SaveStatus } from "./SaveStatus";
import { Section } from "./Section";

type Props = { clip: ClipDetail; onReload: () => void };

/** Confirm who is speaking. Diarization only proposes; the speaker is exported once confirmed. */
export function SpeakerSection({ clip, onReload }: Props) {
  const confirmedKey = clip.record.speaker.speaker_id;
  const confirmed = clip.speakers.find((s) => s.key === confirmedKey);
  const [choice, setChoice] = useState<number | "">(
    confirmed?.id ?? clip.proposed_speaker?.id ?? "",
  );
  const save = useClipEdit("speaker", clip.id);
  const name = (s: { key: string; name?: string | null }) =>
    s.name ? `${s.key} (${s.name})` : s.key;

  return (
    <Section
      title="Speaker"
      id="speaker-title"
      actions={
        confirmed ? (
          <Badge className="bg-success/15 text-emerald-800 dark:text-emerald-300">
            <CheckIcon aria-hidden /> Confirmed
          </Badge>
        ) : (
          <Badge variant="outline">Not confirmed</Badge>
        )
      }
    >
      <p className="flex items-center gap-2 text-sm text-muted-foreground">
        <UserIcon aria-hidden className="size-4" />
        <span>
          Proposed by diarization:{" "}
          <strong className="font-medium text-foreground">
            {clip.proposed_speaker ? name(clip.proposed_speaker) : "none"}
          </strong>
          {confirmed && (
            <>
              . Confirmed <strong className="font-medium text-foreground">{name(confirmed)}</strong>{" "}
              by {clip.record.speaker.reviewer ?? "?"}
            </>
          )}
          .
        </span>
      </p>
      <div className="flex flex-wrap items-end gap-3">
        <div className="grid gap-1.5">
          <Label htmlFor={`speaker-${clip.id}`}>Speaker</Label>
          <NativeSelect
            id={`speaker-${clip.id}`}
            className="w-44"
            value={choice}
            onChange={(e) => setChoice(e.target.value ? Number(e.target.value) : "")}
          >
            <NativeSelectOption value="">Choose…</NativeSelectOption>
            {clip.speakers.map((s) => (
              <NativeSelectOption key={s.id} value={s.id}>
                {name(s)}
              </NativeSelectOption>
            ))}
          </NativeSelect>
        </div>
        <SaveButton
          saving={save.isPending}
          disabled={choice === ""}
          onClick={() =>
            choice !== "" &&
            save.mutate({ revision: clip.record.review.revision, speaker_id: choice })
          }
        >
          Confirm speaker
        </SaveButton>
        <SaveStatus
          what="Speaker"
          error={save.error}
          isSuccess={save.isSuccess}
          submittedAt={save.submittedAt}
          onReload={onReload}
        />
      </div>
    </Section>
  );
}
