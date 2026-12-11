import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { expect, test, vi } from "vitest";

import { useClips } from "@/api/hooks";
import { ClipsPage } from "./ClipsPage";
import { clipsFilter, clipsParams } from "./params";

vi.mock("@/api/hooks", () => ({
  useClips: vi.fn(() => ({ data: { total: 0, items: [] }, isPending: false })),
  useSpeakers: () => ({ data: [] }),
  useSources: () => ({ data: [] }),
}));

test("emotion filter persists with other filters and ignores unsupported labels", () => {
  const filter = {
    delivery: "speaker_smiling" as const,
    eligible: false,
    source_id: 7,
    text: "hello",
  };
  expect(clipsFilter(clipsParams(filter))).toEqual(filter);
  expect(clipsFilter(new URLSearchParams("delivery=invented"))).toEqual({});
});

test("selecting an emotion filters all clips, preserves readiness, and can be cleared", async () => {
  const user = userEvent.setup();
  render(
    <MemoryRouter initialEntries={["/clips?ready=no"]}>
      <ClipsPage />
    </MemoryRouter>,
  );
  await user.selectOptions(
    screen.getByRole("combobox", { name: "Emotion / delivery" }),
    "standalone_laughter",
  );
  await waitFor(() =>
    expect(useClips).toHaveBeenLastCalledWith({ eligible: false, delivery: "standalone_laughter" }),
  );
  await user.click(screen.getByRole("button", { name: "Clear filters" }));
  await waitFor(() => expect(useClips).toHaveBeenLastCalledWith({}));
});
