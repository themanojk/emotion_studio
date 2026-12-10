import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";

import { DashboardPage } from "./DashboardPage";

const stats = {
  sources: 2,
  source_minutes: 95.5,
  sources_without_duration: 0,
  clips: 3,
  clip_minutes: 0.3,
  by_emotion: {
    laugh: { clips: 3, minutes: 0.3, speakers: { Anita: { clips: 3, minutes: 0.3 } } },
  },
  moments: {},
};

afterEach(() => vi.unstubAllGlobals());

test("shows totals and a row per emotion and speaker", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(
      async () =>
        new Response(JSON.stringify(stats), { headers: { "Content-Type": "application/json" } }),
    ),
  );
  render(
    <QueryClientProvider client={new QueryClient()}>
      <DashboardPage />
    </QueryClientProvider>,
  );
  expect(await screen.findByText("95.5 min")).toBeInTheDocument();
  expect(screen.getByRole("cell", { name: "Anita" })).toBeInTheDocument();
});
