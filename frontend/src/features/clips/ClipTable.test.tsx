import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router";
import { toast } from "sonner";
import { afterEach, expect, test, vi } from "vitest";

import { clipSummary } from "@/features/review/test-fixtures";
import { ClipTable } from "./ClipTable";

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

test("copy uses the exact clip review URL without navigating the row", async () => {
  const user = userEvent.setup();
  const copy = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue();
  renderTable();
  await user.click(screen.getByRole("button", { name: "Copy review link for clip 5-12" }));
  expect(copy).toHaveBeenCalledWith(`${window.location.origin}/review/42?status=all`);
  expect(screen.getByLabelText("Current page")).toHaveTextContent("/clips");
  expect(toast.success).toHaveBeenCalledWith("Clip review link copied");
});

test("clipboard denial gives a manual alternative", async () => {
  const user = userEvent.setup();
  vi.spyOn(navigator.clipboard, "writeText").mockRejectedValue(new Error("Denied"));
  renderTable();
  await user.click(screen.getByRole("button", { name: "Copy review link for clip 5-12" }));
  expect(toast.error).toHaveBeenCalledWith("Could not copy the link", {
    description: "Open the clip and copy its address from the browser.",
  });
});
