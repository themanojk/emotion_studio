import { useState } from "react";

import { useClipEdit, type ClipDetail } from "../../api/hooks";
import { SaveStatus } from "./SaveStatus";
import { Section } from "./Section";

type Props = { clip: ClipDetail; onReload: () => void };
type Lang = "hi" | "en";
const LANGS: { code: Lang; name: string }[] = [
  { code: "hi", name: "Hindi (hi)" },
  { code: "en", name: "English (en)" },
];

/** Correct the draft into the exact spoken words, and confirm the languages heard. */
export function TranscriptSection({ clip, onReload }: Props) {
  const t = clip.record.transcript;
  const lang = clip.record.language;
  const [text, setText] = useState(t.verbatim_text ?? t.draft_text);
  const [langs, setLangs] = useState<string[]>(lang.verified ?? lang.requested);
  const save = useClipEdit("transcript", clip.id);

  function toggle(code: Lang) {
    setLangs((l) => (l.includes(code) ? l.filter((x) => x !== code) : [...l, code]));
  }

  return (
    <Section title="Transcript" id="transcript-title">
      <div className="text-sm">
        <p className="text-neutral-600">Draft ({t.status.replaceAll("_", " ")}):</p>
        <p lang="hi" className="rounded bg-neutral-50 p-2">
          {t.draft_text || "(empty)"}
        </p>
      </div>
      <label className="block text-sm">
        Verbatim text: exact words, fillers and English words as spoken; no [laugh] tags
        <textarea
          lang="hi"
          className="mt-1 block w-full rounded border border-neutral-300 p-2"
          rows={3}
          value={text}
          onChange={(e) => setText(e.target.value)}
        />
      </label>
      <fieldset className="flex gap-4 text-sm">
        <legend className="mb-1">Languages heard</legend>
        {LANGS.map((l) => (
          <label key={l.code} className="flex items-center gap-1">
            <input
              type="checkbox"
              checked={langs.includes(l.code)}
              onChange={() => toggle(l.code)}
            />
            {l.name}
          </label>
        ))}
      </fieldset>
      <div className="flex items-center gap-3">
        <button
          type="button"
          className="rounded bg-neutral-900 px-3 py-1.5 text-sm text-white disabled:opacity-50"
          disabled={save.isPending || !text.trim() || langs.length === 0}
          onClick={() =>
            save.mutate({
              revision: clip.record.review.revision,
              verbatim: text,
              languages: langs.filter((x): x is Lang => x === "hi" || x === "en"),
            })
          }
        >
          Save transcript
        </button>
        {t.verbatim_text && (
          <span className="text-sm text-neutral-600">Reviewed text saved ({t.status}).</span>
        )}
        <SaveStatus error={save.error} isSuccess={save.isSuccess} onReload={onReload} />
      </div>
    </Section>
  );
}
