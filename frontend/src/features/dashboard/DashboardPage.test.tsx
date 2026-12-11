import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, expect, test, vi } from "vitest";

import { DashboardPage } from "./DashboardPage";

const zero = { reviewed_hours: 0, approved_hours: 0 };
const stats = {
  sources: 2,
  raw_source_hours: 1.5916,
  sources_without_duration: 0,
  clips: 3,
  clips_by_review_status: { draft: 2, approved: 1 },
  candidate_hours: 0.005,
  approved_hours: 0.0011,
  unreviewed_hours: 0.003,
  training_eligible_clips: 0,
  training_eligible_hours: 0,
  labels: {
    neutral: { reviewed_hours: 0.0011, approved_hours: 0.0011 },
    speaker_smiling: zero,
    speaker_laughing_words: { reviewed_hours: 0.0006, approved_hours: 0 },
    standalone_laughter: zero,
  },
  by_speaker: { spk_001: { neutral: 0.0011 } },
  by_language: { unverified: { neutral: 0.0011 } },
  machine_moments: { pending: 4 },
};

const dashboard = {
  recordings: [
    {
      id: 5,
      seq: 5,
      file_name: "Zakir Khan interview.mp3",
      hours: 2.97,
      clips: 4,
      approved: 2,
      rejected: 1,
      eligible: 2,
      clip_hours: 0.01,
      emotion: {
        standalone_laughter: { clips: 2, seconds: 3 },
        speaker_smiling: { clips: 1, seconds: 1 },
      },
    },
    {
      id: 6,
      seq: 6,
      file_name: "not split.mp3",
      hours: 1,
      clips: 0,
      approved: 0,
      rejected: 0,
      eligible: 0,
      clip_hours: 0,
      emotion: {},
    },
  ],
  speakers: [{ id: 7, name: "Zakir Khan", clips: 4, approved: 2, emotion: {} }],
  reviewers: [
    {
      handle: "auto",
      name: "Automatic approval",
      machine: true,
      approved: 2,
      labels: 2,
      changes: 2,
      last_active: "2026-12-10T10:00:00Z",
    },
  ],
  activity: [{ day: "2026-12-10", people: 3, machine: 2 }],
  runs: [
    {
      id: 16,
      kind: "split",
      status: "failed",
      recording: "Zakir Khan interview.mp3",
      source_id: 5,
      started_at: "2026-12-10T09:00:00Z",
      minutes: 36,
      error: "worker restarted",
    },
  ],
  spot_checks: { waiting: 3, confirmed: 1, rejected: 0 },
  emotion: {
    standalone_laughter: { clips: 2, seconds: 3 },
    speaker_smiling: { clips: 1, seconds: 1 },
  },
};

afterEach(() => vi.unstubAllGlobals());

const answer = async (request: Request) =>
  new Response(
    JSON.stringify(new URL(request.url).pathname.endsWith("/dashboard") ? dashboard : stats),
    {
      headers: { "Content-Type": "application/json" },
    },
  );

test("shows hours by review state, label and speaker", async () => {
  vi.stubGlobal("fetch", vi.fn(answer));
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <DashboardPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  expect(await screen.findByText("1.59 h")).toBeInTheDocument();
  expect(screen.getByRole("cell", { name: "Speaker laughing words" })).toBeInTheDocument();
  // the working view: each recording's progress, speakers, reviewers, activity, jobs
  const progress = await screen.findByRole("table", { name: "Progress per recording" });
  const zakir = within(progress).getByRole("row", { name: /Zakir Khan interview/ });
  expect(within(zakir).getByRole("progressbar", { name: "75% reviewed" })).toBeInTheDocument();
  expect(within(zakir).getByText("2 · 1")).toBeInTheDocument(); // laughs · smiles
  expect(within(progress).getByText("not split yet")).toBeInTheDocument();
  expect(screen.getByText(/3 waiting, 1\s+confirmed, 0 rejected/)).toBeInTheDocument();
  expect(screen.getByText(/3 changes by people/)).toBeInTheDocument();
  expect(screen.getByText("worker restarted")).toBeInTheDocument();
  const statuses = screen.getByRole("list", { name: "Clips by review status" });
  expect(
    within(statuses)
      .getAllByRole("listitem")
      .map((li) => li.textContent),
  ).toEqual(["Draft2", "Approved1"]);
});
