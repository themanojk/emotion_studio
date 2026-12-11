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

/** URL of an analysed recording's audio (16 kHz mono WAV, seekable), for the audio map. */
export function sourceAudioUrl(sourceId: number): string {
  return `/api/v1/sources/${sourceId}/audio`;
}

/** URL of an export's ZIP (the browser downloads it). */
export function exportDownloadUrl(exportId: number): string {
  return `/api/v1/exports/${exportId}/download`;
}

/** Byte transfer progress to the API; cloud saving continues after 100%. */
export function uploadWithProgress(
  request: Request,
  body: FormData,
  onProgress: (percent: number | null) => void,
): Promise<Response> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open(request.method, request.url);
    request.headers.forEach((value, key) => {
      if (key.toLowerCase() !== "content-type") xhr.setRequestHeader(key, value);
    });
    xhr.upload.onprogress = (event) =>
      onProgress(
        event.lengthComputable && event.total > 0
          ? Math.min(100, Math.round((event.loaded / event.total) * 100))
          : null,
      );
    xhr.upload.onload = () => onProgress(100);
    xhr.onload = () =>
      resolve(new Response(xhr.responseText, { status: xhr.status, statusText: xhr.statusText }));
    xhr.onerror = () => reject(new Error("Upload connection failed. Check the API and try again."));
    xhr.onabort = () => reject(new Error("Upload cancelled"));
    xhr.send(body);
  });
}

/** A short preview; loading it never queues audio analysis. */
export function sourcePreviewUrl(sourceId: number): string {
  return `/api/v1/sources/${sourceId}/preview`;
}

/** SHA-256 of a file's bytes, read in pieces (a 4 GB recording never sits in memory whole).
 * Null when the browser cannot hash: the upload then goes ahead and the API checks itself. */
export async function fileSha256(file: Blob): Promise<string | null> {
  try {
    const { createSHA256 } = await import("hash-wasm");
    const hasher = await createSHA256();
    const piece = 16 << 20;
    for (let at = 0; at < file.size; at += piece) {
      hasher.update(new Uint8Array(await file.slice(at, at + piece).arrayBuffer()));
    }
    return hasher.digest("hex");
  } catch {
    return null;
  }
}
