import { Link } from "react-router";

import type { ClipDetail } from "../../api/hooks";
import { hhmmss } from "../../lib/format";
import { StatusBadge } from "./StatusBadge";

type Props = { clip: ClipDetail; query: string };

/** Which clip this is, where it comes from, its state, and what still blocks training use. */
export function ClipHeader({ clip, query }: Props) {
  const rec = clip.record;
  const nav = "rounded border border-neutral-300 bg-white px-3 py-1 text-sm";
  return (
    <header className="space-y-3">
      <div className="flex flex-wrap items-center gap-3">
        <Link to={`/review${query}`} className="text-sm underline">
          ← Queue
        </Link>
        <h1 className="text-2xl font-semibold">Clip {rec.display_number}</h1>
        <StatusBadge status={rec.review.status} />
        <span className="text-sm text-neutral-600">revision {rec.review.revision}</span>
        <span className="ml-auto flex gap-2">
          {clip.prev_id != null ? (
            <Link className={nav} to={`/review/${clip.prev_id}${query}`} aria-keyshortcuts="P">
              ← Previous (P)
            </Link>
          ) : (
            <span className={`${nav} opacity-50`}>← Previous</span>
          )}
          {clip.next_id != null ? (
            <Link className={nav} to={`/review/${clip.next_id}${query}`} aria-keyshortcuts="N">
              Next (N) →
            </Link>
          ) : (
            <span className={`${nav} opacity-50`}>Next →</span>
          )}
        </span>
      </div>
      <p className="text-sm text-neutral-700">
        {rec.source.file_name}, {hhmmss(rec.source.start_seconds)}–{hhmmss(rec.source.end_seconds)}{" "}
        ({rec.audio.duration_seconds.toFixed(2)} s) · <code className="text-xs">{rec.clip_id}</code>
      </p>
      {clip.eligibility_problems.length === 0 ? (
        <p className="rounded border border-emerald-400 bg-emerald-50 p-2 text-sm text-emerald-900">
          Training eligible: every gate passes.
        </p>
      ) : (
        <details className="rounded border border-amber-300 bg-amber-50 p-2 text-sm">
          <summary>
            Not training eligible yet: {clip.eligibility_problems.length} gate
            {clip.eligibility_problems.length === 1 ? "" : "s"} open
          </summary>
          <ul className="mt-1 list-disc pl-6">
            {clip.eligibility_problems.map((p) => (
              <li key={p}>{p}</li>
            ))}
          </ul>
        </details>
      )}
    </header>
  );
}
