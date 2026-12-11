import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router";
import { toast } from "sonner";
import { afterEach, expect, test, vi } from "vitest";

import { getClipAudioLink } from "@/api/hooks";
import { clipSummary } from "@/features/review/test-fixtures";
import { ClipTable } from "./ClipTable";

vi.mock("@/api/hooks", () => ({ getClipAudioLink: vi.fn() }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function Location() {
  return <output aria-label="Current page">{useLocation().pathname}</output>;
}

function renderTable() {
  render(
    <MemoryRouter initialEntries={["/clips"]}>
      <ClipTable items={[clipSummary({ id: 42, display_number: "5-12" })]} />
      <Location />
    </MemoryRouter>,
  );
}

test("copy uses the permanent HTTPS audio URL without navigating the row", async () => {
  const user = userEvent.setup();
  const copy = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue();
  vi.mocked(getClipAudioLink).mockResolvedValue({
    url: "https://storage.googleapis.com/voice-emotion/clips/clip%20name%20%231.wav",
  });
  renderTable();
  await user.click(screen.getByRole("button", { name: "Copy audio URL for clip 5-12" }));
  expect(getClipAudioLink).toHaveBeenCalledWith(42);
  expect(copy).toHaveBeenCalledWith(
    "https://storage.googleapis.com/voice-emotion/clips/clip%20name%20%231.wav",
  );
  expect(screen.getByLabelText("Current page")).toHaveTextContent("/clips");
  expect(toast.success).toHaveBeenCalledWith("Clip audio URL copied", {
    description: "Permanent Cloud Storage audio URL. Public clips open directly in a browser.",
  });
});

test("clipboard denial gives a manual alternative", async () => {
  const user = userEvent.setup();
  vi.spyOn(navigator.clipboard, "writeText").mockRejectedValue(new Error("Denied"));
  vi.mocked(getClipAudioLink).mockResolvedValue({
    url: "https://storage.googleapis.com/voice-emotion/clips/clip%20name%20%231.wav",
  });
  renderTable();
  await user.click(screen.getByRole("button", { name: "Copy audio URL for clip 5-12" }));
  expect(toast.error).toHaveBeenCalledWith("Could not copy the link", {
    description: "Could not fetch or copy the audio URL. Please try again.",
  });
});

test("local-only clips copy an audio endpoint and explain server access", async () => {
  const user = userEvent.setup();
  const copy = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue();
  vi.mocked(getClipAudioLink).mockResolvedValue({
    url: "/api/v1/clips/42/audio?kind=wav",
  });
  renderTable();
  await user.click(screen.getByRole("button", { name: "Copy audio URL for clip 5-12" }));
  expect(copy).toHaveBeenCalledWith(`${window.location.origin}/api/v1/clips/42/audio?kind=wav`);
  expect(toast.success).toHaveBeenCalledWith("Clip audio URL copied", {
    description: "Local audio URL. Recipients need access to this Studio server.",
  });
});
