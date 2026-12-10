import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, expect, test, vi } from "vitest";
import { toast } from "sonner";

import { UploadButton } from "./UploadButton";

const { mutateAsync } = vi.hoisted(() => ({ mutateAsync: vi.fn() }));
vi.mock("@/api/hooks", () => ({
  useUpload: () => ({ mutateAsync, isPending: false }),
  useSpeakers: () => ({
    data: [
      { id: 7, name: "Asha", key: "known" },
      { id: 8, name: "Ravi", key: "other" },
    ],
    isError: false,
  }),
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() } }));
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

async function setup() {
  render(
    <MemoryRouter>
      <UploadButton />
    </MemoryRouter>,
  );
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Upload recordings" }));
  expect(screen.getByRole("dialog")).toBeInTheDocument();
  expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
}

test("popup waits for an explicit upload and submits multiple speaker tags", async () => {
  mutateAsync.mockResolvedValue({ source: { id: 1, file_name: "recording.mp3" }, created: true });
  await setup();
  expect(screen.getByRole("button", { name: "Upload" })).toBeDisabled();
  fireEvent.change(screen.getByLabelText("YouTube video ID or URL"), {
    target: { value: "abcdefghijk" },
  });
  await userEvent.selectOptions(screen.getByLabelText("Speakers (optional)"), ["7", "8"]);
  fireEvent.change(screen.getByLabelText("Add new speakers (comma-separated names)"), {
    target: { value: "New voice, Third voice" },
  });
  const file = new File(["synthetic"], "recording.mp3");
  fireEvent.change(screen.getByLabelText("Recordings to upload"), { target: { files: [file] } });
  expect(mutateAsync).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole("button", { name: "Upload" }));
  await waitFor(() =>
    expect(mutateAsync).toHaveBeenCalledWith(
      expect.objectContaining({
        file,
        permission: true,
        youtube_video_id: "abcdefghijk",
        speaker_ids: [7, 8],
        speaker_names: ["New voice", "Third voice"],
      }),
    ),
  );
});

test("duplicate error stays in the popup for correction", async () => {
  await setup();
  fireEvent.change(screen.getByLabelText("YouTube video ID or URL"), {
    target: { value: "abcdefghijk" },
  });
  mutateAsync.mockRejectedValue(new Error("This YouTube video has already been uploaded"));
  fireEvent.change(screen.getByLabelText("Recordings to upload"), {
    target: { files: [new File(["synthetic"], "recording.mp3")] },
  });
  await userEvent.click(screen.getByRole("button", { name: "Upload" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("already been uploaded");
  expect(screen.getByRole("dialog")).toBeInTheDocument();
  expect(toast.success).not.toHaveBeenCalled();
});
