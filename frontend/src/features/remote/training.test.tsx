import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";
import { TrainingPanel } from "./TrainingPanel";

const json = (value: unknown) =>
  new Response(JSON.stringify(value), { headers: { "Content-Type": "application/json" } });
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});
function setup(multi = false) {
  const sent: { path: string; body: unknown }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (request: Request) => {
      const path = new URL(request.url).pathname;
      if (request.method === "POST") {
        sent.push({ path, body: (await request.json()) as unknown });
        return json({ id: "prepared" });
      }
      if (path.endsWith("configuration"))
        return json({ projects: [{ id: 1, name: "Project" }], blockers: [] });
      if (path.endsWith("capabilities"))
        return json({ local_available: true, cloud_available: true });
      if (path.endsWith("recordings"))
        return json(
          [1, 2].map((id) => ({
            id,
            file_name: `voice-${id}.mp3`,
            source_uri: `gs://voice-emotion/${id}`,
            eligible_clips: 12,
            status: id === 1 ? "trained" : "ready",
            trained_jobs: [],
            speakers: [
              {
                id: multi && id === 2 ? 4 : 3,
                name: multi && id === 2 ? "Second voice" : "Test voice",
                eligible_clips: 12,
                eligible_audio_seconds: id * 1800,
              },
            ],
          })),
        );
      if (path.endsWith("checkpoints"))
        return json(
          [1, 2].map((update) => ({
            id: `checkpoint-${update}`,
            job_id: "old",
            update,
            counter_label: "optimizer update",
            speaker_name: "Test voice",
            speakers: multi
              ? [
                  { id: 3, name: "Test voice", eligible_clips: 12, eligible_audio_seconds: 1800 },
                  { id: 4, name: "Second voice", eligible_clips: 12, eligible_audio_seconds: 3600 },
                ]
              : [],
            recording_names: ["voice-1.mp3", "voice-2.mp3"],
            source_ids: [1, 2],
            clip_count: 24,
            audio_seconds: 120,
            base_model: "IndicF5",
            adapter_uri: "gs://voice-emotion/weights",
            optimizer_available: true,
            verified: true,
            created_at: "2026-12-11T00:00:00Z",
          })),
        );
      return json([]);
    }),
  );
  const query = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  render(
    <QueryClientProvider client={query}>
      <TrainingPanel />
    </QueryClientProvider>,
  );
  return sent;
}

test("trained recordings stay selectable and prepare resolves multiple IDs without a storage URL", async () => {
  const sent = setup(),
    user = userEvent.setup();
  await screen.findByText("voice-1.mp3");
  expect(screen.getByRole("checkbox", { name: "Select voice-1.mp3 for training" })).toBeEnabled();
  expect(screen.queryByLabelText("Voice to train")).not.toBeInTheDocument();
  expect(screen.getByText("12 eligible clips · 30 min 0 sec across voices")).toBeInTheDocument();
  await user.click(screen.getByRole("checkbox", { name: "Select voice-1.mp3 for training" }));
  await user.click(screen.getByRole("checkbox", { name: "Select voice-2.mp3 for training" }));
  expect(screen.getByText("Training done", { exact: true })).toBeInTheDocument();
  expect(
    screen.getByText(
      "2 recordings · 24 eligible clips · 1 hr 30 min 0 sec eligible training audio",
    ),
  ).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Prepare selected for training" }));
  await waitFor(() => expect(sent).toHaveLength(1));
  expect(sent[0]?.path).toBe("/api/v1/training/jobs");
  expect(await screen.findByRole("dialog", { name: "Training progress" })).toBeInTheDocument();
  expect(sent[0]?.body).toMatchObject({ source_ids: [1, 2], project_id: 1 });
  expect(sent[0]?.body).not.toHaveProperty("speaker_id");
  expect(sent.some((item) => item.path.endsWith("/start"))).toBe(false);
});

test("checkpoint comparison requires an explicit environment and test action", async () => {
  const sent = setup(),
    user = userEvent.setup();
  await user.click(
    await screen.findByRole("checkbox", { name: "Test voice · optimizer update 1" }),
  );
  await user.click(screen.getByRole("checkbox", { name: "Test voice · optimizer update 2" }));
  await user.type(
    screen.getByLabelText("Text for every selected checkpoint"),
    "A matching sentence",
  );
  expect(sent).toHaveLength(0);
  await user.selectOptions(screen.getByLabelText("Run on"), "local");
  await user.click(screen.getByRole("button", { name: "Start local checkpoint test" }));
  await waitFor(() => expect(sent).toHaveLength(1));
  expect(sent[0]?.body).toEqual({
    checkpoint_ids: ["checkpoint-1", "checkpoint-2"],
    environment: "local",
    texts: ["A matching sentence"],
  });
});

test("filters recordings and bulk-selects eligible sources without starting work", async () => {
  const sent = setup(),
    user = userEvent.setup();
  await screen.findByText("voice-1.mp3");
  await user.click(screen.getByRole("button", { name: "Training done (1)" }));
  expect(screen.getByText("voice-1.mp3")).toBeInTheDocument();
  expect(screen.queryByText("voice-2.mp3")).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Ready for training (1)" }));
  expect(screen.queryByText("voice-1.mp3")).not.toBeInTheDocument();
  expect(screen.getByText("voice-2.mp3")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Needs review (0)" }));
  expect(screen.getByText("No recordings in this category.")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "All (2)" }));
  await user.click(screen.getByRole("button", { name: "Select all eligible (2)" }));
  expect(screen.getByRole("checkbox", { name: /Select voice-1.mp3/ })).toBeChecked();
  expect(screen.getByRole("checkbox", { name: /Select voice-2.mp3/ })).toBeChecked();
  await user.click(screen.getByRole("button", { name: "Clear selection" }));
  expect(screen.getByRole("checkbox", { name: /Select voice-1.mp3/ })).not.toBeChecked();
  expect(sent).toHaveLength(0);
});

test("selects recordings with different speakers into one training request", async () => {
  const sent = setup(true),
    user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Select all eligible (2)" }));
  expect(screen.getByText(/2 speakers in one shared model/)).toBeInTheDocument();
  expect(
    screen.getByText(
      "2 recordings · 24 eligible clips · 1 hr 30 min 0 sec eligible training audio",
    ),
  ).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Prepare selected for training" }));
  await waitFor(() => expect(sent).toHaveLength(1));
  expect(sent[0]?.body).toMatchObject({ source_ids: [1, 2] });
  expect(sent[0]?.body).not.toHaveProperty("speaker_id");
});

test("shared checkpoint testing requires a reference voice without constraining training selection", async () => {
  const sent = setup(true),
    user = userEvent.setup();
  await user.click(
    await screen.findByRole("checkbox", { name: "Test voice · optimizer update 1" }),
  );
  await user.type(screen.getByLabelText("Text for every selected checkpoint"), "Test words");
  await user.selectOptions(screen.getByLabelText("Run on"), "local");
  expect(screen.getByRole("button", { name: "Start local checkpoint test" })).toBeDisabled();
  await user.selectOptions(screen.getByLabelText("Reference voice for this test"), "4");
  await user.click(screen.getByRole("button", { name: "Start local checkpoint test" }));
  await waitFor(() => expect(sent).toHaveLength(1));
  expect(sent[0]?.body).toMatchObject({
    speaker_id: 4,
    checkpoint_ids: ["checkpoint-1"],
    environment: "local",
  });
});
