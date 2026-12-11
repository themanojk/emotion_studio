import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";

import type { RemoteJob } from "@/api/hooks";

import { RemoteJobsPage } from "./RemoteJobsPage";

const json = (data: unknown) =>
  new Response(JSON.stringify(data), { headers: { "Content-Type": "application/json" } });
const job: RemoteJob = {
  id: "test-job",
  project_id: 1,
  source_uri: "gs://voice-emotion/audio/recording.mp3",
  output_uri: "gs://voice-emotion/GPU_POC/test",
  status: "draft",
  stage: "gpu",
  provider_status: null,
  gpu_type: null,
  stage_hourly_usd: null,
  gpu_seconds: 0,
  cpu_seconds: 0,
  error: null,
  timeline: [],
  gpu_status: "pending",
  cpu_status: "pending",
  allocated_cpu_cores: 0,
  configured_cpu_workers: 4,
  recording_count: 1,
  progress: {
    step: "Waiting",
    completed: null,
    total: null,
    unit: "",
    elapsed_seconds: 0,
    step_elapsed_seconds: 0,
    active_workers: 0,
    active_uploads: 0,
    upload_worker_limit: 8,
    worker_limit: 4,
  },
  created_at: "2026-12-10T10:00:00Z",
  updated_at: "2026-12-10T10:00:00Z",
};

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

function setup(record: RemoteJob = job, blockers: string[] = []) {
  const calls: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (request: Request) => {
      calls.push(`${request.method} ${new URL(request.url).pathname}`);
      if (request.url.endsWith("configuration"))
        return json({
          projects: [{ id: 1, name: "Test project" }],
          blockers,
          gpu_candidates: ["NVIDIA L4"],
          cpu_cores: 16,
          cpu_type: "cpu5c",
          gpu_max_hourly_usd: 0.69,
          cpu_max_hourly_usd: 0.56,
          stage_timeout_seconds: 3600,
        });
      if (request.url.includes("/recordings?")) return json([]);
      if (request.method === "POST") return json(record);
      return json([record]);
    }),
  );
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <RemoteJobsPage />
    </QueryClientProvider>,
  );
  return calls;
}

test("preparing is separate from paid start", async () => {
  const calls = setup();
  await screen.findByText("recording.mp3");
  expect(screen.queryByLabelText("Google Cloud Storage recording")).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Add by storage path" }));
  await userEvent.type(
    screen.getByLabelText("Google Cloud Storage recording"),
    "gs://voice-emotion/audio/new.mp3",
  );
  await userEvent.click(screen.getByRole("button", { name: "Prepare job" }));
  await waitFor(() => expect(calls).toContain("POST /api/v1/remote-jobs"));
  expect(calls.some((call) => call.endsWith("/start"))).toBe(false);
  await userEvent.click(screen.getByRole("button", { name: "Start paid processing" }));
  await waitFor(() => expect(calls).toContain("POST /api/v1/remote-jobs/test-job/start"));
});

test("missing configuration disables paid start", async () => {
  setup(job, ["RUNPOD_GCS_SECRET_NAME"]);
  expect(await screen.findByRole("button", { name: "Start paid processing" })).toBeDisabled();
  expect(screen.getByText(/Setup needed before starting/)).toBeInTheDocument();
});

test("progress labels measured units and exposes cancellation", async () => {
  const calls = setup({
    ...job,
    status: "running",
    stage: "cpu",
    gpu_seconds: 90,
    progress: {
      step: "Transcribing clips",
      completed: 3,
      total: 10,
      unit: "clips",
      elapsed_seconds: 12,
      step_elapsed_seconds: 12,
      active_workers: 4,
      active_uploads: 0,
      upload_worker_limit: 8,
      worker_limit: 4,
      processed_audio_ms: 45000,
      duration_ms: 10800000,
    },
  });
  expect(await screen.findByText("30% of this step")).toBeInTheDocument();
  expect(screen.getByText("3 / 10 clips")).toBeInTheDocument();
  expect(screen.getByText("0h 1m 30s")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Cancel job" }));
  await waitFor(() => expect(calls).toContain("POST /api/v1/remote-jobs/test-job/cancel"));
});

test("setup checkpoints distinguish worker and coordinator health", async () => {
  setup({
    ...job,
    status: "running",
    provider_status: "RUNNING",
    updated_at: new Date().toISOString(),
    progress: {
      ...job.progress,
      step: "Installing worker and models",
      updated_at: new Date(Date.now() - 120000).toISOString(),
    },
  });
  expect(await screen.findByText("Current step: Installing worker and models")).toBeInTheDocument();
  expect(screen.getByText(/Coordinator connected/)).toBeInTheDocument();
  expect(screen.getByText(/coordinator is still monitoring the pod/)).toBeInTheDocument();
  expect(screen.queryByText(/Check that the coordinator is running/)).not.toBeInTheDocument();
  expect(screen.getByText(/Time remaining: not available/)).toBeInTheDocument();
});

test("shows stage durations, allocated cores and completed clip counts", async () => {
  setup({
    ...job,
    status: "running",
    stage: "cpu",
    gpu_status: "complete · compute released",
    cpu_status: "allocated",
    allocated_cpu_cores: 16,
    configured_cpu_workers: 4,
    recording_count: 1,
    timeline: [
      {
        stage: "gpu",
        attempt: 1,
        name: "Installing Python dependencies",
        status: "completed",
        started_at: "2026-12-10T10:00:00Z",
        elapsed_seconds: 60,
        unit: "",
      },
    ],
    progress: {
      ...job.progress,
      step: "Transcribing clips",
      completed_clips: 8,
      total_clips: 20,
      active_workers: 4,
      active_uploads: 0,
      upload_worker_limit: 8,
    },
  });
  expect(await screen.findByText("GPU · complete · compute released")).toBeInTheDocument();
  expect(screen.getByText("Clips transcribed: 8 / 20")).toBeInTheDocument();
  expect(screen.getByText(/16 cores allocated · 4 workers/)).toBeInTheDocument();
  expect(screen.getByRole("cell", { name: "Installing Python dependencies" })).toBeInTheDocument();
  expect(screen.getByRole("cell", { name: "0h 1m 0s" })).toBeInTheDocument();
});

test("configuration is hidden until the corner button opens its accessible dialog", async () => {
  const calls = setup();
  await screen.findByText("recording.mp3");
  expect(screen.queryByText("Test configuration and limits")).not.toBeInTheDocument();
  await userEvent.click(
    screen.getByRole("button", { name: "Processing configuration and limits" }),
  );
  expect(screen.getByRole("dialog", { name: "Test configuration and limits" })).toBeInTheDocument();
  expect(screen.getByText(/NVIDIA L4/)).toBeInTheDocument();
  await userEvent.keyboard("{Escape}");
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(calls.some((call) => call.startsWith("POST"))).toBe(false);
});

test("step history shows newest first without changing the source timeline", async () => {
  const timeline = [
    {
      stage: "gpu",
      attempt: 1,
      name: "First step",
      status: "completed",
      started_at: "2026-12-10T10:00:00Z",
      elapsed_seconds: 3,
      unit: "",
    },
    {
      stage: "cpu",
      attempt: 1,
      name: "Latest step",
      status: "completed",
      started_at: "2026-12-10T10:02:00Z",
      elapsed_seconds: 5,
      unit: "",
    },
  ];
  setup({ ...job, status: "completed", timeline });
  const region = await screen.findByRole("region", { name: "Step history and durations" });
  const rows = within(region).getAllByRole("row");
  expect(rows[1]).toHaveTextContent("Latest step");
  expect(rows[2]).toHaveTextContent("First step");
  expect(timeline[0]?.name).toBe("First step");
});

test("allocated time ticks every second between server polls", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  setup({
    ...job,
    status: "running",
    gpu_status: "allocated",
    gpu_seconds: 30,
    updated_at: new Date().toISOString(),
  });
  await screen.findByText("0h 0m 30s");
  await act(async () => {
    await vi.advanceTimersByTimeAsync(1000);
  });
  expect(screen.getByText("0h 0m 31s")).toBeInTheDocument();
});

test("released GPU time stays fixed while the CPU stage is active", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  setup({
    ...job,
    status: "running",
    stage: "cpu",
    gpu_status: "complete · compute released",
    gpu_seconds: 30,
    cpu_status: "allocated",
    cpu_seconds: 10,
    updated_at: new Date().toISOString(),
  });
  await screen.findByText("0h 0m 30s");
  await act(async () => {
    await vi.advanceTimersByTimeAsync(1000);
  });
  expect(screen.getByText("0h 0m 30s")).toBeInTheDocument();
  expect(screen.getByText("0h 0m 11s")).toBeInTheDocument();
});
