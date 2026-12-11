import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, expect, test, vi } from "vitest";

import type { Machine, Run, Source, SourceRuns } from "@/api/hooks";

import { LibraryPage } from "./LibraryPage";

const { mutate, runs, machines } = vi.hoisted(() => ({
  mutate: vi.fn(),
  runs: { data: [] as SourceRuns[] },
  machines: { data: [] as Machine[] },
}));
const source = (id: number, name: string, state = "new"): Source =>
  ({
    id,
    file_name: name,
    duration_s: 60,
    added_at: "2026-12-11T04:00:00Z",
    progress: { state, moments: 0, unanswered: 0, clips: 0, done: [] },
  }) as unknown as Source;
const run = (over: Partial<Run>): Run =>
  ({
    id: 1,
    kind: "find",
    status: "done",
    step: null,
    pct: null,
    error: null,
    started_at: "2026-12-11T04:00:00Z",
    finished_at: null,
    stages: [],
    log: [],
    ...over,
  }) as Run;

vi.mock("@/api/hooks", () => ({
  useSources: () => ({
    data: [source(1, "one.mp3"), source(2, "two.mp3", "running"), source(3, "three.mp3")],
    isPending: false,
    error: null,
  }),
  useProcessMany: () => ({ mutate, isPending: false }),
  useRuns: (ids: number[]) => ({
    data: runs.data.filter((x) => ids.includes(x.source_id)),
    isPending: false,
    error: null,
  }),
  useJobAction: () => ({ mutate: vi.fn(), isPending: false }),
  useRemoteConfiguration: () => ({ data: { blockers: [] } }),
  useMachines: () => ({ data: machines.data }),
}));
vi.mock("./UploadButton", () => ({ UploadButton: () => null }));
vi.mock("./YouTubeImport", () => ({ YouTubeImport: () => null }));
vi.mock("./SourceSpeakers", () => ({ SourceSpeakers: () => null }));
vi.mock("./RightsCell", () => ({ RightsCell: () => null }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
afterEach(() => {
  machines.data = [];
  cleanup();
  vi.clearAllMocks();
  localStorage.clear();
});

const page = () =>
  render(
    <MemoryRouter>
      <LibraryPage />
    </MemoryRouter>,
  );

test("pick several recordings and process them together", async () => {
  runs.data = [
    {
      source_id: 2,
      file_name: "two.mp3",
      runs: [run({ id: 9, status: "running", kind: "split" })],
    },
    { source_id: 3, file_name: "three.mp3", runs: [] },
  ];
  page();
  // what is running now is shown without picking anything
  const panel = screen.getByRole("list", { name: "Processing" });
  expect(within(panel).getByText("two.mp3")).toBeInTheDocument();
  expect(within(panel).queryByText("three.mp3")).not.toBeInTheDocument();

  await userEvent.click(screen.getByRole("checkbox", { name: "Select three.mp3" }));
  await userEvent.click(screen.getByRole("checkbox", { name: "Select one.mp3" }));
  expect(screen.getByText("2 selected")).toBeInTheDocument();
  expect(within(panel).getByText("three.mp3")).toBeInTheDocument(); // picked ones join the panel
  const bar = screen.getByRole("toolbar", { name: "Selected recordings" });
  await userEvent.click(within(bar).getByRole("button", { name: "Find laughs" }));
  expect(mutate).toHaveBeenCalledWith(
    { source_ids: [3, 1], job: "find", where: "here" },
    expect.anything(),
  );

  // on rented machines: analysis and split; finding laughs stays here
  await userEvent.click(screen.getByRole("radio", { name: "Remote GPU" }));
  expect(within(bar).getByRole("button", { name: "Find laughs" })).toBeDisabled();
  await userEvent.click(within(bar).getByRole("button", { name: "Analyse audio" }));
  expect(mutate).toHaveBeenLastCalledWith(
    { source_ids: [3, 1], job: "analyse", where: "gpu" },
    expect.anything(),
  );
  await userEvent.click(within(bar).getByRole("button", { name: "Split by speaker" }));
  expect(mutate).toHaveBeenLastCalledWith(
    { source_ids: [3, 1], job: "split", where: "gpu" },
    expect.anything(),
  );
  // or all of it on a rented CPU machine, no GPU
  await userEvent.click(screen.getByRole("radio", { name: "Remote CPU" }));
  expect(within(bar).getByRole("button", { name: "Find laughs" })).toBeDisabled();
  await userEvent.click(within(bar).getByRole("button", { name: "Split by speaker" }));
  expect(mutate).toHaveBeenLastCalledWith(
    { source_ids: [3, 1], job: "split", where: "cpu" },
    expect.anything(),
  );
});

test("a finished job keeps its steps and a timestamped log", async () => {
  runs.data = [
    {
      source_id: 1,
      file_name: "one.mp3",
      runs: [
        run({
          finished_at: "2026-12-11T04:02:00Z",
          stages: [
            {
              key: "listen",
              label: "Listening for laughter",
              started_at: "2026-12-11T04:00:05Z",
              ended_at: "2026-12-11T04:01:50Z",
              skipped: false,
            },
          ],
          log: [
            { at: "2026-12-11T04:00:00Z", text: "Started finding laughs of one.mp3" },
            { at: "2026-12-11T04:02:00Z", text: "Done in 2.0 min" },
          ],
        }),
      ],
    },
  ];
  page();
  const [history] = screen.getAllByTitle("Job history: each step's times and the log");
  if (!history) throw new Error("no history button");
  await userEvent.click(history);
  const sheet = screen.getByRole("dialog");
  expect(within(sheet).getByText("Listening for laughter")).toBeInTheDocument();
  expect(within(sheet).getByText("1 min 45 s")).toBeInTheDocument();
  expect(within(sheet).getByText(/took 2 min 00 s/)).toBeInTheDocument();
  expect(within(sheet).getByText("Done in 2.0 min")).toBeInTheDocument();
  expect(within(sheet).getAllByRole("listitem").length).toBeGreaterThanOrEqual(3);
});

test("a recording not analysed yet offers Analyse audio, not Find laughs", async () => {
  runs.data = [];
  page();
  const row = screen.getByRole("row", { name: /one\.mp3/ });
  expect(within(row).queryByRole("link", { name: /Find laughs/ })).not.toBeInTheDocument();
  await userEvent.click(within(row).getByRole("button", { name: "Analyse audio" }));
  expect(mutate).toHaveBeenCalledWith(
    { source_ids: [1], job: "analyse", where: "here" },
    expect.anything(),
  );
});

test("a failed job can be tried again from the processing panel, a GPU analysis too", async () => {
  localStorage.setItem("library.tracked", JSON.stringify([1]));
  runs.data = [
    {
      source_id: 1,
      file_name: "one.mp3",
      runs: [
        run({
          kind: "analyse",
          where: "gpu",
          status: "failed",
          error: "GPU stage failed (GatedRepoError)",
          finished_at: "2026-12-11T04:02:00Z",
        }),
      ],
    },
  ];
  page();
  expect(screen.getByText("GPU stage failed (GatedRepoError)")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Try again" })).toBeEnabled();
});

test("the shared machines show what each is doing and its queue in order", () => {
  const at = (m: number) => new Date(Date.now() - m * 60_000).toISOString();
  const item = (seq: number, file_name: string, state: string, over = {}) => ({
    seq,
    run_id: 30 + seq,
    source_id: seq,
    file_name,
    state,
    step: null,
    queued_at: at(10),
    started_at: null,
    ended_at: null,
    ...over,
  });
  machines.data = [
    {
      id: "g",
      stage: "gpu",
      phase: "working",
      machine: "NVIDIA RTX PRO 4000 Blackwell",
      jobs_at_once: 1,
      analysis: false,
      requested_at: at(10),
      ready_at: at(7),
      ended_at: null,
      seconds: 600,
      hourly_usd: 0.57,
      cost_usd: 0.1,
      setup: [{ name: "Installing Python dependencies", started_at: at(8), ended_at: at(7) }],
      stops_at: null,
      error: null,
      items: [
        item(1, "one.mp3", "done", { started_at: at(7), ended_at: at(3) }),
        item(2, "two.mp3", "working", {
          step: "Finding who speaks when (embeddings: 12 of 40)",
          started_at: at(3),
        }),
        item(3, "three.mp3", "waiting"),
      ],
    },
  ];
  page();
  const card = screen.getByLabelText("GPU machine");
  expect(within(card).getByText("Working")).toBeInTheDocument();
  expect(within(card).getByText(/up 10 min/)).toBeInTheDocument();
  expect(within(card).getByLabelText("Now")).toHaveTextContent(
    "two: Finding who speaks when (embeddings: 12 of 40)",
  );
  const queue = within(within(card).getByLabelText("Queue")).getAllByRole("listitem");
  expect(queue.map((li) => li.getAttribute("data-state"))).toEqual(["done", "working", "waiting"]);
  expect(queue[0]).toHaveTextContent("Done in 4 min 00 s");
  expect(queue[2]).toHaveTextContent("Waiting (1 ahead)");
  expect(within(card).getByText(/ready in 3 min 00 s/)).toBeInTheDocument();
});
