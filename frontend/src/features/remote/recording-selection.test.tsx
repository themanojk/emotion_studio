import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";

import { RecordingSelection } from "./RecordingSelection";

const json = (value: unknown) =>
  new Response(JSON.stringify(value), { headers: { "Content-Type": "application/json" } });
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function setup() {
  const calls: { path: string; body: unknown }[] = [];
  const items = ["first", "second", "done"].map((name) => ({
    uri: `gs://voice-emotion/audio/${name}.mp3`,
    file_name: `${name}.mp3`,
    size_bytes: 1000,
    generation: 1,
    status: name === "done" ? "completed" : "draft",
    job_id: name,
    output_uri: `gs://voice-emotion/GPU_POC/${name}`,
    batch_parent: name === "done" ? "completed-parent" : null,
  }));
  vi.stubGlobal(
    "fetch",
    vi.fn(async (request: Request) => {
      const path = new URL(request.url).pathname;
      if (request.method === "GET") return json(items);
      calls.push({ path, body: request.body ? await request.json() : null });
      return json({
        id: path.endsWith("/reprocess") ? "done-reprocess" : "shared-batch",
        status: "draft",
      });
    }),
  );
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <RecordingSelection projectId={1} canStart />
    </QueryClientProvider>,
  );
  return calls;
}

test("preparing a mixed selection creates a fresh draft for a processed recording without starting compute", async () => {
  const calls = setup();
  expect(await screen.findByLabelText("Select done.mp3")).toBeEnabled();
  expect(screen.getByText("Processed")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Select eligible recordings" }));
  await userEvent.click(screen.getByRole("button", { name: "Prepare selected (3)" }));
  await waitFor(() =>
    expect(calls).toEqual([
      { path: "/api/v1/remote-jobs/done/reprocess", body: null },
      {
        path: "/api/v1/remote-jobs/batches",
        body: { job_ids: ["first", "second", "done-reprocess"] },
      },
    ]),
  );
  expect(await screen.findByText(/Prepared; no compute started/)).toBeInTheDocument();
  expect(screen.getAllByRole("link", { name: "Open results folder" })).toHaveLength(3);
});

test("paid start starts only the shared parent, never an individual recording", async () => {
  const calls = setup();
  await screen.findByLabelText("Select first.mp3");
  await userEvent.click(screen.getByRole("button", { name: "Select eligible recordings" }));
  await userEvent.click(screen.getByRole("button", { name: "Start shared paid batch (3)" }));
  await waitFor(() =>
    expect(calls.map((call) => call.path)).toEqual([
      "/api/v1/remote-jobs/done/reprocess",
      "/api/v1/remote-jobs/batches",
      "/api/v1/remote-jobs/shared-batch/start",
    ]),
  );
});

test("reprocess only prepares a draft and never starts compute", async () => {
  const calls = setup();
  await userEvent.click(await screen.findByRole("button", { name: "Prepare reprocess" }));
  await waitFor(() =>
    expect(calls.map((call) => call.path)).toEqual(["/api/v1/remote-jobs/done/reprocess"]),
  );
});

test("a processed recording can be selected on its own, including one from a completed batch", async () => {
  const calls = setup();
  await userEvent.click(await screen.findByLabelText("Select done.mp3"));
  await userEvent.click(screen.getByRole("button", { name: "Prepare selected (1)" }));
  await waitFor(() =>
    expect(calls).toEqual([
      { path: "/api/v1/remote-jobs/done/reprocess", body: null },
      { path: "/api/v1/remote-jobs/batches", body: { job_ids: ["done-reprocess"] } },
    ]),
  );
  expect(screen.getByText("Processed")).toBeInTheDocument();
});
