import type { ClipFilter, ReviewStatus } from "../../api/hooks";

export const STATUSES: ReviewStatus[] = ["draft", "needs_correction", "approved", "rejected"];

/** The queue filter lives in the URL (?status=&suggestion=), so the clip page and reloads keep it. */
export function filterFromParams(params: URLSearchParams): ClipFilter {
  const status = params.get("status");
  const suggestion = params.get("suggestion");
  return {
    ...(STATUSES.includes(status as ReviewStatus) ? { status: status as ReviewStatus } : {}),
    ...(suggestion === "yes" || suggestion === "no"
      ? { has_suggestion: suggestion === "yes" }
      : {}),
  };
}

export function filterToParams(f: ClipFilter): string {
  const p = new URLSearchParams();
  if (f.status) p.set("status", f.status);
  if (f.has_suggestion !== undefined) p.set("suggestion", f.has_suggestion ? "yes" : "no");
  const s = p.toString();
  return s ? `?${s}` : "";
}
