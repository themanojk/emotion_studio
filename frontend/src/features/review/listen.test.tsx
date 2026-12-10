import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { asHeard } from "./listen";
import { ListenThroughPage } from "./ListenThroughPage";
import { clipDetail, clipSummary } from "./test-fixtures";

type Call = { method: string; path: string; body: unknown };
let calls: Call[] = [];

const json = (b: unknown, status = 200) =>
  new Response(JSON.stringify(b), { status, headers: { "Content-Type": "application/json" } });

const second = (() => {
  const c = clipDetail({ id: 8, prev_id: 7, next_id: null });
  return { ...c, record: { ...c.record, display_number: "1-2" } };
})();

beforeEach(() => {
  calls = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (request: Request) => {
      const path = new URL(request.url).pathname;
      const body = request.method === "GET" ? undefined : await request.clone().json();
      calls.push({ method: request.method, path, body });
      if (path === "/api/v1/clips")
        return json({
          total: 2,
          items: [clipSummary(), clipSummary({ id: 8, display_number: "1-2" })],
        });
      if (path === "/api/v1/clips/7" || path === "/api/v1/clips/7/approve")
        return json(clipDetail());
      if (path.startsWith("/api/v1/clips/8")) return json(second);
      return json({ detail: "not found" }, 404);
    }),
  );
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

test("approving as heard uses what the machine proposed, and checks pass only for it", () => {
  const { body, blocked } = asHeard(clipDetail());
  expect(blocked).toBeNull();
  expect(body).toMatchObject({ speaker_id: 1, languages: ["hi", "en"], split: "train" });
  expect(body?.verbatim).toBeTruthy();
});

test("listen through: a clip heard to the end is approved, N rejects with a reason", async () => {
  const router = createMemoryRouter([{ path: "/review/listen", element: <ListenThroughPage /> }], {
    initialEntries: ["/review/listen"],
  });
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  expect(await screen.findByText(/Clip 1 of 2/)).toBeInTheDocument();
  await screen.findByRole("heading", { name: /Clip 1-1/ });
  const audio = document.querySelector("audio");
  if (!audio) throw new Error("no player");
  // nothing is approved before the clip has been heard
  expect(calls.some((c) => c.method === "PUT")).toBe(false);
  fireEvent.ended(audio);
  await waitFor(
    () => expect(calls.find((c) => c.path === "/api/v1/clips/7/approve")).toBeTruthy(),
    {
      timeout: 3000,
    },
  );

  expect(await screen.findByText(/Clip 2 of 2/)).toBeInTheDocument();
  await screen.findByRole("heading", { name: /Clip 1-2/ });
  await userEvent.keyboard("n");
  await userEvent.keyboard("1");
  await waitFor(() =>
    expect(calls.find((c) => c.path === "/api/v1/clips/8/review")?.body).toMatchObject({
      status: "rejected",
      reasons: ["no laughter"],
    }),
  );
  expect(await screen.findByText("1 approved, 1 rejected, 0 left for later.")).toBeInTheDocument();
});
