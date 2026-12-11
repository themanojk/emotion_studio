import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";
import { type TrainingJob } from "@/api/hooks";
import { TrainingProgressSheet } from "./TrainingProgressSheet";
import { TrainingRunCard } from "./TrainingRunCard";

const action = vi.hoisted(() => ({ mutate: vi.fn(), isPending: false, error: null }));
vi.mock("@/api/hooks", () => ({ useTrainingAction: () => action }));
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});
const job: TrainingJob = {
  id: "training-test",
  project_id: 1,
  kind: "training",
  status: "running",
  recording_names: ["Recording.mp3"],
  speaker_name: "Test voice",
  clip_count: 24,
  audio_seconds: 90,
  epochs: 1,
  environment: "cloud",
  step: "Training voice",
  completed: 5,
  total: 10,
  updates: 5,
  gpu_type: "GPU",
  started_at: null,
  ended_at: null,
  error: null,
  output_uri: null,
  can_resume: false,
  reference_clip_id: null,
  reference_text: null,
  samples: [],
  created_at: "2026-12-11T00:00:00Z",
};

test("drawer displays changing progress and closing does not cancel the job", async () => {
  const onClose = vi.fn();
  const view = render(<TrainingProgressSheet jobId={job.id} job={job} onClose={onClose} />);
  const dialog = screen.getByRole("dialog", { name: "Training progress" });
  expect(within(dialog).getByText("24 input clips")).toBeInTheDocument();
  expect(within(dialog).getByRole("progressbar")).toHaveAttribute("value", "5");
  view.rerender(
    <TrainingProgressSheet jobId={job.id} job={{ ...job, completed: 8 }} onClose={onClose} />,
  );
  expect(within(dialog).getByRole("progressbar")).toHaveAttribute("value", "8");
  await userEvent.click(within(dialog).getByRole("button", { name: "Close" }));
  expect(onClose).toHaveBeenCalledOnce();
  expect(action.mutate).not.toHaveBeenCalled();
});

test("paid start opens progress only after a successful start response", async () => {
  const onOpenProgress = vi.fn();
  render(<TrainingRunCard job={{ ...job, status: "ready" }} onOpenProgress={onOpenProgress} />);
  await userEvent.click(screen.getByRole("button", { name: "Start paid training" }));
  expect(action.mutate).toHaveBeenCalledWith(
    { id: job.id, action: "start" },
    { onSuccess: onOpenProgress },
  );
  expect(onOpenProgress).not.toHaveBeenCalled();
  action.mutate.mock.calls[0]?.[1].onSuccess();
  expect(onOpenProgress).toHaveBeenCalledOnce();
});
