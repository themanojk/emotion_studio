import type { ClipDetail, Schemas } from "@/api/hooks";

import { CHECKS } from "./quality";
import { initialSpans, spansForApproval, toBody } from "./spans";

export type Approval = Schemas["ApproveEdit"];

/** What approving a clip "as heard" saves when nobody changed anything on screen: the pre-marked
 * laughter (or the whole clip as neutral), the draft text, the proposed speaker, the languages
 * asked for, and every listening check passed. `blocked` says why it cannot be approved so. */
export function asHeard(clip: ClipDetail): { body: Approval | null; blocked: string | null } {
  const rec = clip.record;
  const spans = spansForApproval(initialSpans(rec).spans, rec.audio.duration_seconds);
  const expressive = spans.some((s) => s.label && s.label !== "neutral");
  const speaker =
    clip.speakers.find((s) => s.key === rec.speaker.speaker_id) ?? clip.proposed_speaker;
  const text = (rec.transcript.verbatim_text ?? rec.transcript.draft_text).trim();
  const languages = (rec.language.verified ?? rec.language.requested).filter(
    (l): l is "hi" | "en" => l === "hi" || l === "en",
  );
  const failed = CHECKS.find(([k]) => rec.quality[k] === false);
  const blocked = !speaker
    ? "no speaker was proposed"
    : !text
      ? "the transcript is empty"
      : languages.length === 0
        ? "no language is set"
        : failed
          ? `a listening check was answered No (${failed[1]})`
          : null;
  if (blocked || !speaker) return { body: null, blocked };
  return {
    blocked: null,
    body: {
      revision: rec.review.revision,
      spans: toBody(spans),
      verbatim: text,
      languages,
      speaker_id: speaker.id,
      split: rec.split === "unassigned" ? "train" : rec.split,
      quality: Object.fromEntries(
        CHECKS.filter(([k]) => k !== "own_laugh" || expressive).map(([k]) => [k, true]),
      ),
    },
  };
}
