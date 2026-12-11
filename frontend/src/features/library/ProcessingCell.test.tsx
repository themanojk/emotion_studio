import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, test } from "vitest";

import type { Source } from "@/api/hooks";

import { ProcessingCell } from "./ProcessingCell";

type Status = NonNullable<Source["progress"]>;
const status = (over: Partial<Status>): Status => ({
  state: "done",
  job: null,
  pct: null,
  step: null,
  error: null,
  finished_at: null,
  moments: 0,
  unanswered: 0,
  clips: 0,
  analysed: false,
  done: [],
  ...over,
});

afterEach(cleanup);

test("a recording says whether it is processed, and how far a job has got", () => {
  render(<ProcessingCell progress={status({ state: "new" })} />);
  expect(screen.getByText("Not processed")).toBeTruthy();
  cleanup();
  render(<ProcessingCell progress={status({ state: "running", job: "split", pct: 42 })} />);
  expect(screen.getByText(/Splitting by speaker/).textContent).toContain("42%");
  expect(screen.getByRole("progressbar")).toBeTruthy();
  cleanup();
  render(
    <ProcessingCell
      progress={status({
        job: "build",
        moments: 12,
        unanswered: 1,
        clips: 11,
        done: ["find", "build"],
      })}
    />,
  );
  expect(screen.getByText("Processed")).toBeTruthy();
  expect(screen.getByText("12 moments · 1 to answer · 11 clips")).toBeTruthy();
  cleanup();
  // a later split failed: still processed, with a note
  render(
    <ProcessingCell
      progress={status({
        state: "failed",
        job: "split",
        error: "boom",
        clips: 1335,
        done: ["split"],
      })}
    />,
  );
  expect(screen.getByText("Processed")).toBeTruthy();
  expect(screen.getByText("Last split failed")).toBeTruthy();
  cleanup();
  render(
    <ProcessingCell progress={status({ state: "failed", job: "find", error: "no librosa" })} />,
  );
  expect(screen.getByText("Finding laughs failed")).toBeTruthy();
});

test("an analysed recording with nothing found yet says Analysed", () => {
  render(<ProcessingCell progress={status({ analysed: true, job: "analyse" })} />);
  expect(screen.getByText("Analysed")).toBeInTheDocument();
});
