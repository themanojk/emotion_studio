import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import type { AudioMapData, MomentsPage as Page, Moment } from "@/api/hooks";
import { TooltipProvider } from "@/components/ui/tooltip";

import { cleanupNotes } from "./cleanup";
import { MomentsPage } from "./MomentsPage";
import { byStrength, nextPending } from "./order";

const moment = (id: number, at_s: number, score: number, over: Partial<Moment> = {}): Moment => ({
  id,
  at_s,
  start_s: at_s - 0.2,
  end_s: at_s + 0.4,
  score,
  below_threshold: score < 0.07,
  origin: "auto",
  decision: "pending",
  decided_by: null,
  reviewer: null,
  music: 0,
  crowd: 0,
  clips: [],
  voice: null,
  voice_confidence: null,
  voice_ambiguous: false,
  ...over,
});

const page = (moments: Moment[], over: Partial<Page> = {}): Page => ({
  source: {
    id: 1,
    file_name: "learn.mp3",
    duration_s: 2815,
    sample_rate: 44100,
    channels: 2,
    licence_note: "own recording",
    added_at: "2026-12-10T00:00:00Z",
  } as Page["source"],
  category: "laugh",
  analysed: false,
  voices: null,
  threshold: 0.07,
  moments,
  to_build: moments.filter((m) => m.decision === "accepted" && m.clips.length === 0).length,
  runs: [],
  ...over,
});

const audioMap: AudioMapData = {
  source_id: 1,
  duration_s: 20,
  start_s: 0,
  end_s: 20,
  bin_s: 10,
  levels: {
    peak: [0.5, 0.1],
    rms: [0.1, 0.01],
    loudness_db: [-20, -40],
    noise_db: [-50, -50],
    silence: [0, 0.5],
    clipped: [0, 0],
    spectrum: { bands_hz: [40, 4000], db_range: [-100, -10], data: "AAAAAA==" },
  },
  sounds: [
    { key: "laugh", label: "Laughter", colour: "#f5a623", threshold: 0.07, values: [0, 0.4] },
  ],
  turns: [{ start_s: 0, end_s: 10, label: "SPEAKER_00" }],
  overlaps: [],
  voices: [{ label: "SPEAKER_00", name: "Zakir", speaker_id: 3, colour: "#3b82f6" }],
  summary: {
    speech: 0.5,
    overlap: 0,
    silence: 0.25,
    laugh: 0.05,
    music: 0.15,
    crowd: 0,
    noise_floor_db: -38,
    speech_db: -22,
    snr_db: 12,
    clipped_s: 0,
    voice_seconds: { SPEAKER_00: 10 },
  },
};

type Call = { method: string; path: string; body: unknown };
let calls: Call[] = [];
let data: Page;
let clipList: { total: number; items: unknown[] } = { total: 0, items: [] };

beforeEach(() => {
  calls = [];
  clipList = { total: 0, items: [] };
  vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue(undefined);
  vi.spyOn(HTMLMediaElement.prototype, "pause").mockReturnValue(undefined);
  vi.stubGlobal(
    "fetch",
    vi.fn(async (request: Request) => {
      const path = new URL(request.url).pathname;
      const body = request.method === "GET" ? undefined : await request.clone().text();
      calls.push({ method: request.method, path, body: body ? JSON.parse(body) : undefined });
      const json = (b: unknown, status = 200) =>
        new Response(JSON.stringify(b), {
          status,
          headers: { "Content-Type": "application/json" },
        });
      if (path === "/api/v1/sources/1/moments") return json(data);
      if (path === "/api/v1/clips") return json(clipList);
      if (path === "/api/v1/sources/1/audio-map") return json(audioMap);
      const put = path.match(/^\/api\/v1\/moments\/(\d+)$/);
      if (put) {
        // the server keeps the answer: later reads of the page include it
        const answer = JSON.parse(body ?? "{}") as Pick<Moment, "decision">;
        data = page(data.moments.map((x) => (x.id === Number(put[1]) ? { ...x, ...answer } : x)));
        return json(data.moments.find((x) => x.id === Number(put[1])));
      }
      if (path === "/api/v1/sources/1/split")
        return json({ id: 10, kind: "split", status: "queued", step: "waiting", pct: 0 }, 202);
      const job = path.match(/^\/api\/v1\/runs\/(\d+)\/(cancel|retry)$/);
      if (job)
        return json({ id: Number(job[1]), kind: "split", status: "queued", step: null, pct: 0 });
      if (path === "/api/v1/sources/1/build")
        return json({ id: 9, kind: "build", status: "queued", step: "waiting", pct: 0 }, 202);
      return json({ detail: "not found" }, 404);
    }),
  );
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function renderPage() {
  const router = createMemoryRouter([{ path: "/library/:sourceId", element: <MomentsPage /> }], {
    initialEntries: ["/library/1"],
  });
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <TooltipProvider>
        <RouterProvider router={router} />
      </TooltipProvider>
    </QueryClientProvider>,
  );
}

test("order: strongest first, and the next unanswered one wraps around", () => {
  const list = byStrength([moment(1, 10, 0.02), moment(2, 20, 0.09), moment(3, 30, 0.05)]);
  expect(list.map((m) => m.id)).toEqual([2, 3, 1]);
  expect(nextPending(list, 3)?.id).toBe(1);
  expect(nextPending(list, 1)?.id).toBe(2);
  expect(nextPending([moment(1, 1, 0.1, { decision: "accepted" })], 1)).toBeNull();
});

test("Y and N answer the strongest moment first and move on; Build sends the Yes answers", async () => {
  data = page([moment(1, 317, 0.042), moment(2, 1029, 0.097), moment(3, 2499, 0.077)]);
  renderPage();
  const player = await screen.findByRole("complementary", { name: "Current moment" });
  expect(within(player).getByText("at 0:17:09")).toBeInTheDocument(); // 0.097 is the strongest

  await userEvent.keyboard("y");
  await waitFor(() =>
    expect(calls.find((c) => c.method === "PUT")?.path).toBe("/api/v1/moments/2"),
  );
  expect(calls.find((c) => c.method === "PUT")?.body).toEqual({ decision: "accepted" });
  expect(await within(player).findByText("at 0:41:39")).toBeInTheDocument();
  expect(HTMLMediaElement.prototype.play).toHaveBeenCalled(); // the next one plays by itself

  await userEvent.keyboard("n");
  await waitFor(() =>
    expect(calls.filter((c) => c.method === "PUT").map((c) => c.path)).toContain(
      "/api/v1/moments/3",
    ),
  );

  const build = await screen.findByRole("button", { name: /Build 1 clip from Yes answers/ });
  await userEvent.click(build);
  await waitFor(() =>
    expect(calls.some((c) => c.method === "POST" && c.path === "/api/v1/sources/1/build")).toBe(
      true,
    ),
  );
});

test("a recording never scanned offers the scan", async () => {
  data = page([]);
  renderPage();
  expect(await screen.findByText("No moments yet")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: /Find laughs/ })).toBeEnabled();
});

test("Split by speaker queues a split", async () => {
  data = page([]);
  renderPage();
  await userEvent.click(await screen.findByRole("button", { name: /Split by speaker/ }));
  await waitFor(() =>
    expect(calls.some((c) => c.method === "POST" && c.path === "/api/v1/sources/1/split")).toBe(
      true,
    ),
  );
});

test("a running job can be cancelled, and a failed one started again", async () => {
  const run = (status: "running" | "failed", error: string | null = null) =>
    ({ id: 7, kind: "split", status, step: "diarizing", pct: 40, error }) as Page["runs"][number];
  data = page([], { runs: [run("running")] });
  renderPage();
  await userEvent.click(await screen.findByRole("button", { name: "Cancel" }));
  await waitFor(() =>
    expect(calls.some((c) => c.method === "POST" && c.path === "/api/v1/runs/7/cancel")).toBe(true),
  );
  cleanup();
  data = page([], { runs: [run("failed", "interrupted: the worker stopped")] });
  renderPage();
  expect(await screen.findByText(/Splitting by speaker failed/)).toBeTruthy();
  await userEvent.click(screen.getByRole("button", { name: "Try again" }));
  await waitFor(() =>
    expect(calls.some((c) => c.method === "POST" && c.path === "/api/v1/runs/7/retry")).toBe(true),
  );
});

test("a running job lists every step, each with its time, and the time left", async () => {
  const ago = (s: number) => new Date(Date.now() - s * 1000).toISOString();
  const stage = (key: string, label: string, more: object = {}) => ({
    key,
    label,
    started_at: null,
    ended_at: null,
    skipped: false,
    ...more,
  });
  data = page([], {
    runs: [
      {
        id: 7,
        kind: "split",
        status: "running",
        step: "finding who speaks (segmentation 3/10)",
        pct: 25,
        error: null,
        started_at: ago(400),
        finished_at: null,
        stages: [
          stage("laugh", "Listening for laughter", { started_at: ago(300), ended_at: ago(240) }),
          stage("audio", "Reading the recording", { skipped: true }),
          stage("speakers", "Finding who speaks", { started_at: ago(240) }),
          stage("asr", "Loading the speech recogniser"),
        ],
      } as Page["runs"][number],
    ],
  });
  renderPage();
  const steps = await screen.findByRole("list", { name: "Steps" });
  const rows = within(steps).getAllByRole("listitem");
  expect(rows.map((r) => r.dataset.state)).toEqual(["done", "skipped", "running", "waiting"]);
  expect(rows[0]?.textContent).toContain("1 min 00 s");
  expect(rows[1]?.textContent).toContain("not needed");
  expect(rows[2]?.textContent).toMatch(/segmentation 3\/10.*4 min 0\d s/);
  // 5 min for the first 25%: about 15 min to go
  expect(screen.getByRole("status").textContent).toMatch(
    /5 min 0\d s so far · about 15 min \d\d s left/,
  );
});

test("a disabled Build says why", async () => {
  data = page([
    moment(1, 1029, 0.097, {
      decision: "accepted",
      clips: [{ id: 1, display_number: "1-1", review_status: "draft" }],
    }),
    moment(2, 1096, 0.01, { decision: "rejected" }),
  ]);
  renderPage();
  expect(await screen.findByRole("note")).toHaveTextContent(
    "Nothing new to build: all 1 Yes answer has its clip already.",
  );
  expect(screen.getByRole("button", { name: "Build clips" })).toBeDisabled();
});

test("a build's steps become a share of the work in plain words", async () => {
  const { runProgress } = await import("./progress");
  const run = (step: string) =>
    ({ id: 1, kind: "build", status: "running", step, pct: null }) as Parameters<
      typeof runProgress
    >[0];
  expect(runProgress(run("diarization part 15/22 (1.5 of 178.0 min)"))).toEqual({
    pct: 43,
    text: "Finding who speaks: part 15 of 22",
  });
  expect(runProgress(run("clip 21/42 at 1:23:45"))).toEqual({
    pct: 82,
    text: "Transcribing and cutting clip 21 of 42 (1:23:45)",
  });
  expect(runProgress({ ...run("listening"), kind: "find", pct: 40 }).pct).toBe(40);
});

test("an analysed recording says so and shows who most likely laughs", async () => {
  data = page([moment(1, 1029, 0.097, { voice: 2, voice_confidence: 0.8 })], {
    analysed: true,
    voices: 2,
  });
  renderPage();
  expect(await screen.findByText(/Analysed: 2 voices found/)).toBeInTheDocument();
  expect(screen.getByRole("cell", { name: "Voice 2" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Analyse audio/ })).not.toBeInTheDocument();
  // the audio map: what is in the recording, and what that means for cleanup
  const map = await screen.findByRole("img", { name: /Audio map from 0:00:00 to 0:00:20/ });
  expect(map).toBeInTheDocument();
  expect(screen.getByText("Zakir", { selector: "span" })).toBeInTheDocument();
  expect(screen.getByText("12 dB")).toBeInTheDocument();
  expect(screen.getByText(/Noisy: speech is only 12 dB above the background/)).toBeInTheDocument();
  expect(screen.getByText(/Music in 15%/)).toBeInTheDocument();
});

test("cleanup notes say what the numbers mean", () => {
  const clean = { ...audioMap.summary, snr_db: 30, noise_floor_db: -60, music: 0, silence: 0 };
  expect(cleanupNotes(clean, 600).map((n) => [n.key, n.level])).toEqual([["snr", "info"]]);
  const rough = { ...clean, snr_db: 20, clipped_s: 2.5, speech_db: -35, overlap: 0.05 };
  expect(cleanupNotes(rough, 600).map((n) => n.key)).toEqual(["snr", "clip", "quiet", "overlap"]);
});

test("a recording not analysed yet offers Analyse audio first", async () => {
  data = page([]);
  renderPage();
  expect(await screen.findByText(/Not analysed yet/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: /Analyse audio/ })).toBeInTheDocument();
});

test("a split recording shows its clips, not an empty moments list", async () => {
  data = page([]);
  clipList = {
    total: 1,
    items: [
      {
        id: 5,
        display_number: "8-1",
        source_file: "talk.mp3",
        start_s: 20,
        duration_s: 10.2,
        proposed_speaker: "Voice 1",
        speaker_confirmed: false,
        review_status: "approved",
        training_eligible: false,
        draft_text: "हाँ ठीक है",
        verbatim_text: null,
      },
    ],
  };
  renderPage();
  const card = await screen.findByLabelText("Clips from this recording");
  expect(within(card).getByText("8-1")).toBeInTheDocument();
  expect(within(card).getByText("हाँ ठीक है")).toBeInTheDocument();
  expect(screen.queryByText("No moments yet")).not.toBeInTheDocument();
});
