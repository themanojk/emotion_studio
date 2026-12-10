import { useState } from "react";

import { useClipEdit, type ClipDetail } from "../../api/hooks";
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
    <Section title="Speaker" id="speaker-title">
      <p className="text-sm">
        Proposed by diarization:{" "}
        <strong>{clip.proposed_speaker ? name(clip.proposed_speaker) : "none"}</strong>.{" "}
        {confirmed ? (
          <>
            Confirmed: <strong>{name(confirmed)}</strong> by {clip.record.speaker.reviewer ?? "?"}.
          </>
        ) : (
          "Not confirmed yet."
        )}
      </p>
      <div className="flex flex-wrap items-center gap-3">
        <label className="text-sm">
          Speaker{" "}
          <select
            className="rounded border border-neutral-300 px-2 py-1"
            value={choice}
            onChange={(e) => setChoice(e.target.value ? Number(e.target.value) : "")}
          >
            <option value="">Choose…</option>
            {clip.speakers.map((s) => (
              <option key={s.id} value={s.id}>
                {name(s)}
              </option>
            ))}
          </select>
        </label>
        <button
          type="button"
          className="rounded bg-neutral-900 px-3 py-1.5 text-sm text-white disabled:opacity-50"
          disabled={save.isPending || choice === ""}
          onClick={() =>
            choice !== "" &&
            save.mutate({ revision: clip.record.review.revision, speaker_id: choice })
          }
        >
          Confirm speaker
        </button>
        <SaveStatus error={save.error} isSuccess={save.isSuccess} onReload={onReload} />
      </div>
    </Section>
  );
}
