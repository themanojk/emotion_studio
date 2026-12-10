import { useEffect, useRef } from "react";
import { useNavigate, useParams, useSearchParams } from "react-router";

import { useClip } from "../../api/hooks";
import { QueryState } from "../../components/QueryState";
import { AudioSection } from "./AudioSection";
import { ClipHeader } from "./ClipHeader";
import { DecisionSection } from "./DecisionSection";
import { filterFromParams, filterToParams } from "./filter";
import { isTyping } from "./isTyping";
import { QualitySection } from "./QualitySection";
import { RightsSection } from "./RightsSection";
import { SpeakerSection } from "./SpeakerSection";
import { TranscriptSection } from "./TranscriptSection";
import type { PlayerControls } from "./Waveform";
import { WordsSection } from "./WordsSection";

/** Review one clip: listen, label delivery spans, correct the text, confirm speaker and checks,
 * then decide. Each part saves on its own, against the revision it was loaded at. */
export function ClipReviewPage() {
  const clipId = Number(useParams().clipId);
  const [params] = useSearchParams();
  const filter = filterFromParams(params);
  const query = filterToParams(filter);
  const { data: clip, isPending, error, refetch } = useClip(clipId, filter);
  const player = useRef<PlayerControls | null>(null);
  const navigate = useNavigate();

  const prev = clip?.prev_id;
  const next = clip?.next_id;
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (isTyping(e.target) || e.metaKey || e.ctrlKey || e.altKey) return;
      if (e.key === " ") {
        e.preventDefault();
        player.current?.playPause();
      } else if ((e.key === "n" || e.key === "N") && next != null) {
        void navigate(`/review/${next}${query}`);
      } else if ((e.key === "p" || e.key === "P") && prev != null) {
        void navigate(`/review/${prev}${query}`);
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [prev, next, query, navigate]);

  const reload = () => void refetch();

  return (
    <QueryState isPending={isPending} error={error}>
      {clip && (
        // sections keep their unsaved input until another clip is opened
        <div key={clip.id} className="space-y-4">
          <ClipHeader clip={clip} query={query} />
          <AudioSection
            clip={clip}
            onPlayer={(c) => {
              player.current = c;
            }}
            onReload={reload}
          />
          <WordsSection
            words={clip.record.transcript.words}
            onSeek={(t) => player.current?.seek(t)}
          />
          <TranscriptSection clip={clip} onReload={reload} />
          <SpeakerSection clip={clip} onReload={reload} />
          <QualitySection clip={clip} onReload={reload} />
          <RightsSection clip={clip} onReload={reload} />
          <DecisionSection clip={clip} onReload={reload} />
          {clip.revisions.length > 0 && (
            <details className="text-sm">
              <summary>History ({clip.revisions.length} earlier revisions)</summary>
              <ul className="mt-1 list-disc pl-6">
                {clip.revisions.map((r) => (
                  <li key={r.revision}>
                    revision {r.revision} → {r.note ?? "change"} by {r.changed_by ?? "?"},{" "}
                    {new Date(r.created_at).toLocaleString()}
                  </li>
                ))}
              </ul>
            </details>
          )}
        </div>
      )}
    </QueryState>
  );
}
