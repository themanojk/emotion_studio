import { useEffect, useRef } from "react";
import { useNavigate, useParams, useSearchParams } from "react-router";

import { useClip } from "@/api/hooks";
import { QueryState } from "@/components/QueryState";

import { ClipSkeleton } from "./ClipSkeleton";
import { ClipWorkspace } from "./ClipWorkspace";
import { filterFromParams, filterToParams } from "./filter";
import { isTyping } from "@/lib/isTyping";
import type { PlayerControls } from "./Waveform";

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
    <QueryState isPending={isPending} error={error} skeleton={<ClipSkeleton />}>
      {clip && (
        <ClipWorkspace
          key={clip.id}
          clip={clip}
          query={query}
          playerRef={player}
          onReload={reload}
          onNext={() => void navigate(next != null ? `/review/${next}${query}` : `/review${query}`)}
        />
      )}
    </QueryState>
  );
}
