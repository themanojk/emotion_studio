import createClient from "openapi-fetch";

import { getReviewer } from "../lib/reviewer";
import type { paths } from "./schema";

/** Typed client for the backend. Types come from `make gen-api` (OpenAPI -> schema.d.ts).
 * fetch is looked up per call so tests can stub it. */
export const api = createClient<paths>({
  baseUrl: window.location.origin,
  fetch: (request) => globalThis.fetch(request),
});

// No login yet: every request says who is reviewing (the API falls back to the tenant's owner).
api.use({
  onRequest({ request }) {
    const handle = getReviewer();
    if (handle) request.headers.set("X-User-Handle", handle);
    return request;
  },
});

/** URL of a clip's audio for <audio>/wavesurfer (media elements fetch it themselves). */
export function clipAudioUrl(clipId: number, kind: "wav" | "archive"): string {
  return `/api/v1/clips/${clipId}/audio?kind=${kind}`;
}

/** URL of a moment's snippet (the moment with a few seconds either side). */
export function momentAudioUrl(momentId: number): string {
  return `/api/v1/moments/${momentId}/audio`;
}

/** URL of an export's ZIP (the browser downloads it). */
export function exportDownloadUrl(exportId: number): string {
  return `/api/v1/exports/${exportId}/download`;
}
