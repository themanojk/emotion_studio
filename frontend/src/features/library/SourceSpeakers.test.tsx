import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";
import type { Source } from "@/api/hooks";
import { SourceSpeakers } from "./SourceSpeakers";

const { mutateAsync } = vi.hoisted(() => ({ mutateAsync: vi.fn() }));
vi.mock("@/api/hooks", () => ({
  useSourceSpeakers: () => ({ mutateAsync, isPending: false }),
  useSpeakers: () => ({
    data: [
      { id: 7, name: "Asha", key: "one" },
      { id: 8, name: "Ravi", key: "two" },
    ],
    isError: false,
  }),
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn() } }));
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

const source = { id: 1, file_name: "recording.mp3", upload_speaker_ids: [7] } as Source;

test("displays participant names and saves added and removed tags", async () => {
  mutateAsync.mockResolvedValue({});
  render(<SourceSpeakers source={source} />);
  expect(screen.getByText("Asha")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Edit speakers for recording.mp3" }));
  expect(screen.getByRole("checkbox", { name: "Asha" })).toBeChecked();
  await userEvent.click(screen.getByRole("checkbox", { name: "Asha" }));
  await userEvent.click(screen.getByRole("checkbox", { name: "Ravi" }));
  await userEvent.type(screen.getByLabelText("Add new names (comma-separated)"), "Mira");
  await userEvent.click(screen.getByRole("button", { name: "Save speakers" }));
  await waitFor(() =>
    expect(mutateAsync).toHaveBeenCalledWith({
      sourceId: 1,
      speaker_ids: [8],
      speaker_names: ["Mira"],
    }),
  );
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
});

test("can remove all tags and keeps errors visible", async () => {
  mutateAsync.mockRejectedValue(new Error("Could not save speakers"));
  render(<SourceSpeakers source={source} />);
  await userEvent.click(screen.getByRole("button", { name: "Edit speakers for recording.mp3" }));
  await userEvent.click(screen.getByRole("button", { name: "Remove all tags" }));
  await userEvent.click(screen.getByRole("button", { name: "Save speakers" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Could not save speakers");
  expect(mutateAsync).toHaveBeenCalledWith({ sourceId: 1, speaker_ids: [], speaker_names: [] });
});
