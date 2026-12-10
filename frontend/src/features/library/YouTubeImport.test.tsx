import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { describe, expect, it, vi } from "vitest";

import { YouTubeImport } from "./YouTubeImport";

const { mutateAsync } = vi.hoisted(() => ({ mutateAsync: vi.fn() }));
vi.mock("@/api/hooks", () => ({ useYouTubeImport: () => ({ mutateAsync, isPending: false }) }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

describe("YouTube import authorization", () => {
  it("requires permission and evidence before submitting one video", async () => {
    mutateAsync.mockResolvedValue({ source: { id: 7 }, created: false });
    render(
      <MemoryRouter>
        <YouTubeImport />
      </MemoryRouter>,
    );
    const button = screen.getByRole("button", { name: "Import recording" });
    expect(button).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Import a YouTube recording"), {
      target: { value: "dQw4w9WgXcQ" },
    });
    fireEvent.change(screen.getByLabelText("Permission record reference"), {
      target: { value: "consent-1" },
    });
    expect(button).toBeDisabled();
    fireEvent.click(screen.getByRole("checkbox"));
    expect(button).toBeEnabled();
    fireEvent.click(button);
    await waitFor(() =>
      expect(mutateAsync).toHaveBeenCalledWith({
        url: "dQw4w9WgXcQ",
        evidence_ref: "consent-1",
        permission: true,
      }),
    );
  });
});
