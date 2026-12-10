import { afterEach, expect, test, vi } from "vitest";
import { uploadWithProgress } from "./client";

afterEach(() => vi.unstubAllGlobals());

test("reports measured transfer, preserves reviewer header, and returns HTTP errors for caller handling", async () => {
  const progress = vi.fn();
  const headers = vi.fn();
  const send = vi.fn();
  const xhr = {
    open: vi.fn(),
    setRequestHeader: headers,
    send,
    upload: {
      onprogress: null as
        ((e: { lengthComputable: boolean; loaded: number; total: number }) => void) | null,
      onload: null as (() => void) | null,
    },
    onload: null as (() => void) | null,
    onerror: null as (() => void) | null,
    onabort: null as (() => void) | null,
    responseText: '{"detail":"duplicate"}',
    status: 409,
    statusText: "Conflict",
  };
  vi.stubGlobal(
    "XMLHttpRequest",
    class {
      constructor() {
        return xhr;
      }
    },
  );
  const body = new FormData();
  const promise = uploadWithProgress(
    new Request("http://localhost/api/v1/sources", {
      method: "POST",
      headers: { "X-User-Handle": "owner", "Content-Type": "multipart/form-data; boundary=wrong" },
    }),
    body,
    progress,
  );
  expect(send).toHaveBeenCalledWith(body);
  expect(headers).toHaveBeenCalledWith("x-user-handle", "owner");
  expect(headers).not.toHaveBeenCalledWith("content-type", expect.anything());
  xhr.upload.onprogress?.({ lengthComputable: true, loaded: 25, total: 100 });
  expect(progress).toHaveBeenLastCalledWith(25);
  xhr.upload.onload?.();
  expect(progress).toHaveBeenLastCalledWith(100);
  xhr.onload?.();
  expect((await promise).status).toBe(409);
});
