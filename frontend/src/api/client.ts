import createClient from "openapi-fetch";

import type { paths } from "./schema";

/** Typed client for the backend. Types come from `make gen-api` (OpenAPI -> schema.d.ts).
 * fetch is looked up per call so tests can stub it. */
export const api = createClient<paths>({
  baseUrl: window.location.origin,
  fetch: (request) => globalThis.fetch(request),
});
