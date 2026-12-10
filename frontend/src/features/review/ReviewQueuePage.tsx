import { Link, useSearchParams } from "react-router";

import { useClips, type ReviewStatus } from "../../api/hooks";
import { QueryState } from "../../components/QueryState";
import { hhmmss, labelName } from "../../lib/format";
import { filterFromParams, filterToParams, STATUSES } from "./filter";
import { StatusBadge } from "./StatusBadge";

/** The review queue: every clip in recording order, filtered by status and laughter suggestion. */
export function ReviewQueuePage() {
  const [params, setParams] = useSearchParams();
  const filter = filterFromParams(params);
  const { data, isPending, error } = useClips(filter);
  const query = filterToParams(filter);

  function update(next: typeof filter) {
    setParams(new URLSearchParams(filterToParams(next).slice(1)));
  }

  return (
    <section aria-labelledby="review-title" className="space-y-4">
      <div className="flex flex-wrap items-end gap-6">
        <h1 id="review-title" className="text-2xl font-semibold">
          Review
        </h1>
        <label className="flex flex-col text-sm">
          Status
          <select
            className="rounded border border-neutral-300 bg-white px-2 py-1"
            value={filter.status ?? ""}
            onChange={(e) =>
              update({
                ...filter,
                status: (e.target.value || undefined) as ReviewStatus | undefined,
              })
            }
          >
            <option value="">All</option>
            {STATUSES.map((s) => (
              <option key={s} value={s}>
                {labelName(s)}
              </option>
            ))}
          </select>
        </label>
        <label className="flex flex-col text-sm">
          Laughter suggestion
          <select
            className="rounded border border-neutral-300 bg-white px-2 py-1"
            value={filter.has_suggestion === undefined ? "" : filter.has_suggestion ? "yes" : "no"}
            onChange={(e) =>
              update({
                ...filter,
                has_suggestion: e.target.value === "" ? undefined : e.target.value === "yes",
              })
            }
          >
            <option value="">Any</option>
            <option value="yes">With a suggestion</option>
            <option value="no">Without</option>
          </select>
        </label>
        {data && (
          <p className="text-sm text-neutral-600" aria-live="polite">
            {data.total} clip{data.total === 1 ? "" : "s"}
          </p>
        )}
      </div>
      <QueryState isPending={isPending} error={error}>
        {data?.total === 0 ? (
          <p className="text-neutral-600">No clips match. Build some with emotion-clips build.</p>
        ) : (
          <table className="w-full border-collapse bg-white text-sm">
            <thead>
              <tr className="border-b text-left">
                <th className="p-2">Clip</th>
                <th className="p-2">Recording</th>
                <th className="p-2">At</th>
                <th className="p-2">Length</th>
                <th className="p-2">Status</th>
                <th className="p-2">Suggestions</th>
                <th className="p-2">Spans</th>
                <th className="p-2">Draft text</th>
              </tr>
            </thead>
            <tbody>
              {data?.items.map((c) => (
                // the clip link covers the whole row, so a click anywhere opens it
                <tr key={c.id} className="relative border-b hover:bg-neutral-50">
                  <td className="p-2 font-medium">
                    <Link
                      className="underline after:absolute after:inset-0 after:content-['']"
                      to={`/review/${c.id}${query}`}
                    >
                      {c.display_number}
                    </Link>
                  </td>
                  <td className="p-2">{c.source_file}</td>
                  <td className="p-2 tabular-nums">{hhmmss(c.start_s)}</td>
                  <td className="p-2 tabular-nums">{c.duration_s.toFixed(1)} s</td>
                  <td className="p-2">
                    <span className="flex flex-wrap gap-1">
                      <StatusBadge status={c.review_status} />
                      {c.training_eligible && (
                        <span className="rounded border border-emerald-400 px-1.5 py-0.5 text-xs text-emerald-900">
                          Eligible
                        </span>
                      )}
                    </span>
                  </td>
                  <td className="p-2 tabular-nums">{c.suggestions}</td>
                  <td className="p-2 tabular-nums">{c.reviewed_spans}</td>
                  <td className="max-w-md truncate p-2" lang="hi" title={c.draft_text}>
                    {c.draft_text}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </QueryState>
    </section>
  );
}
