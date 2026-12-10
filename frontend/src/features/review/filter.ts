import type { ClipFilter, QueueStatus, ReviewStatus } from "@/api/hooks";

export const STATUSES: ReviewStatus[] = ["draft", "needs_correction", "approved", "rejected"];
const QUEUE_STATUSES: QueueStatus[] = ["to_review", "second_listen", "spot_check", ...STATUSES];

/** The queue filter lives in the URL (?status=&suggestion=), so the clip page and reloads keep it.
 * Without a status the queue shows what still needs a listener; ?status=all shows every clip. */
export function filterFromParams(params: URLSearchParams): ClipFilter {
  const status = params.get("status");
  const suggestion = params.get("suggestion");
  return {
    ...(status === "all"
      ? {}
      : { status: QUEUE_STATUSES.find((s) => s === status) ?? "to_review" }),
    ...(suggestion === "yes" || suggestion === "no"
      ? { has_suggestion: suggestion === "yes" }
      : {}),
  };
}

export function filterToParams(f: ClipFilter): string {
  const p = new URLSearchParams();
  if (!f.status) p.set("status", "all");
  else if (f.status !== "to_review") p.set("status", f.status);
  if (f.has_suggestion !== undefined) p.set("suggestion", f.has_suggestion ? "yes" : "no");
  const s = p.toString();
  return s ? `?${s}` : "";
}
