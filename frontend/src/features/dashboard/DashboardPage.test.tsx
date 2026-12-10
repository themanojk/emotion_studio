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

afterEach(() => vi.unstubAllGlobals());

test("shows hours by review state, label and speaker", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(
      async () =>
        new Response(JSON.stringify(stats), { headers: { "Content-Type": "application/json" } }),
    ),
  );
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <DashboardPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  expect(await screen.findByText("1.59 h")).toBeInTheDocument();
  expect(screen.getByRole("cell", { name: "Speaker laughing words" })).toBeInTheDocument();
  expect(screen.getByRole("cell", { name: "spk_001" })).toBeInTheDocument();
  const statuses = screen.getByRole("list", { name: "Clips by review status" });
  expect(
    within(statuses)
      .getAllByRole("listitem")
      .map((li) => li.textContent),
  ).toEqual(["Draft2", "Approved1"]);
});
