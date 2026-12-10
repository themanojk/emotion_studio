import { useEffect, useState } from "react";

import { useClipEdit, type ClipDetail } from "@/api/hooks";
import { SaveButton } from "@/components/SaveButton";
import { Badge } from "@/components/ui/badge";
import { Checkbox } from "@/components/ui/checkbox";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";

import { SaveStatus } from "./SaveStatus";
import { Section } from "./Section";

type Props = {
  clip: ClipDetail;
  onReload: () => void;
  /** The text and languages as they stand on screen, saved or not (for "Approve as heard"). */
  onDraft?: (text: string, languages: string[]) => void;
};
type Lang = "hi" | "en";
const LANGS: { code: Lang; name: string }[] = [
  { code: "hi", name: "Hindi (hi)" },
  { code: "en", name: "English (en)" },
];

/** Correct the draft into the exact spoken words, and confirm the languages heard. */
export function TranscriptSection({ clip, onReload, onDraft }: Props) {
  const t = clip.record.transcript;
  const lang = clip.record.language;
  const [text, setText] = useState(t.verbatim_text ?? t.draft_text);
  const [langs, setLangs] = useState<string[]>(lang.verified ?? lang.requested);
  const save = useClipEdit("transcript", clip.id);
  useEffect(() => onDraft?.(text, langs), [text, langs, onDraft]);

  function toggle(code: Lang) {
    setLangs((l) => (l.includes(code) ? l.filter((x) => x !== code) : [...l, code]));
  }

  return (
    <Section
      title="Transcript"
      id="transcript-title"
      description="Exact words as spoken: fillers and English words included, no [laugh] tags."
      actions={
        t.verbatim_text ? (
          <Badge variant="secondary">Reviewed ({t.status.replaceAll("_", " ")})</Badge>
        ) : (
          <Badge variant="outline">Draft only</Badge>
        )
      }
    >
      <div className="space-y-1.5">
        <p className="text-xs font-medium text-muted-foreground">
          Draft ({t.status.replaceAll("_", " ")})
        </p>
        <p lang="hi" className="rounded-lg bg-muted/60 px-3 py-2 text-sm leading-relaxed">
          {t.draft_text || "(empty)"}
        </p>
      </div>
      <div className="space-y-1.5">
        <Label htmlFor={`verbatim-${clip.id}`}>Verbatim text</Label>
        <Textarea
          id={`verbatim-${clip.id}`}
          lang="hi"
          rows={3}
          className="text-sm leading-relaxed"
          value={text}
          onChange={(e) => setText(e.target.value)}
        />
      </div>
      <fieldset className="flex flex-wrap items-center gap-4">
        <legend className="mb-2 text-sm font-medium">Languages heard</legend>
        {LANGS.map((l) => (
          <Label key={l.code} className="font-normal">
            <Checkbox checked={langs.includes(l.code)} onCheckedChange={() => toggle(l.code)} />
            {l.name}
          </Label>
        ))}
      </fieldset>
      <div className="flex flex-wrap items-center gap-3">
        <SaveButton
          saving={save.isPending}
          disabled={!text.trim() || langs.length === 0}
          onClick={() =>
            save.mutate({
              revision: clip.record.review.revision,
              verbatim: text,
              languages: langs.filter((x): x is Lang => x === "hi" || x === "en"),
            })
          }
        >
          Save transcript
        </SaveButton>
        <SaveStatus
          what="Transcript"
          error={save.error}
          isSuccess={save.isSuccess}
          submittedAt={save.submittedAt}
          onReload={onReload}
        />
      </div>
    </Section>
  );
}
