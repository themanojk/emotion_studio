import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import type { SpeakerSummary } from "@/api/hooks";
import { TooltipProvider } from "@/components/ui/tooltip";

import { clipSummary } from "../review/test-fixtures";
import { ClipsPage } from "../clips/ClipsPage";
import { SpeakersPage } from "./SpeakersPage";

type Call = { method: string; url: URL; body: unknown };
let calls: Call[] = [];

const json = (b: unknown, status = 200) =>
  new Response(JSON.stringify(b), { status, headers: { "Content-Type": "application/json" } });

const speaker = (over: Partial<SpeakerSummary>): SpeakerSummary => ({
  id: 1,
  key: "spk_001",
  name: null,
  clips: 9,
  confirmed: 8,
  approved: 8,
  eligible: 0,
  laughing: 8,
  seconds: 84,
  recordings: ["learn.mp3"],
  sample_clip_id: 7,
  ...over,
});

let speakers: SpeakerSummary[] = [];
let sources: { id: number; file_name: string }[] = [];
let clipTotal = 1;

beforeEach(() => {
  calls = [];
  sources = [];
  clipTotal = 1;
  speakers = [speaker({}), speaker({ id: 2, key: "spk_002", clips: 2, approved: 0, seconds: 0 })];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (request: Request) => {
      const url = new URL(request.url);
      const body = request.method === "GET" ? undefined : await request.clone().json();
      calls.push({ method: request.method, url, body });
      const path = url.pathname;
      if (path === "/api/v1/speakers" && request.method === "POST") {
        const name = (body as { name: string }).name;
        if (speakers.some((s) => s.name?.toLowerCase() === name.toLowerCase()))
          return json({ detail: "A speaker with this name already exists in this project" }, 422);
        const added = speaker({
          id: 3,
          key: "speaker_new",
          name,
          clips: 0,
          approved: 0,
          confirmed: 0,
          recordings: [],
          sample_clip_id: null,
          seconds: 0,
        });
        speakers.push(added);
        return json(added, 201);
      }
      if (path === "/api/v1/speakers") return json(speakers);
      if (path === "/api/v1/speakers/1" && request.method === "PATCH") {
        const name = (body as { name: string }).name.trim();
        speakers = speakers.map((s) => (s.id === 1 ? { ...s, name } : s));
        return json({ id: 1, key: "spk_001", name });
      }
      if (path === "/api/v1/speakers/2/merge") {
        speakers = speakers.filter((s) => s.id === 1).map((s) => ({ ...s, clips: 11 }));
        return json({ into: { id: 1, key: "spk_001", name: "Ravi" }, clips_moved: 2 });
      }
      if (path === "/api/v1/sources") return json(sources);
      if (path === "/api/v1/clips")
        return json({
          total: clipTotal,
          items: [clipSummary({ verbatim_text: "भाई बड़ा भाई हूँ", speaker_confirmed: true })],
        });
      return json({ detail: "not found" }, 404);
    }),
  );
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function renderAt(path: string) {
  const router = createMemoryRouter(
    [
      { path: "/speakers", element: <SpeakersPage /> },
      { path: "/clips", element: <ClipsPage /> },
    ],
    { initialEntries: [path] },
  );
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <TooltipProvider>
        <RouterProvider router={router} />
      </TooltipProvider>
    </QueryClientProvider>,
  );
  return router;
}

test("speakers: name a voice, then merge a second id into it", async () => {
  renderAt("/speakers");
  const name = await screen.findByLabelText("Name of spk_001");
  await userEvent.type(name, "Ravi{Enter}");
  await waitFor(() =>
    expect(calls.find((c) => c.method === "PATCH")?.body).toEqual({ name: "Ravi" }),
  );
  expect(await screen.findByRole("button", { name: "Play a sample of Ravi" })).toBeInTheDocument();

  vi.spyOn(window, "confirm").mockReturnValue(true);
  await userEvent.selectOptions(screen.getByLabelText("Same voice as (for spk_002)"), "1");
  await userEvent.click(screen.getByRole("button", { name: /Merge/ }));
  await waitFor(() => expect(calls.find((c) => c.method === "POST")?.body).toEqual({ into_id: 1 }));
  await waitFor(() => expect(screen.queryByText("spk_002")).not.toBeInTheDocument());
  // the clip count opens that speaker's clips
  expect(screen.getByRole("link", { name: "11" })).toHaveAttribute("href", "/clips?speaker=1");
});

test("clips: filters live in the URL and reach the API", async () => {
  const router = renderAt("/clips?speaker=1&ready=no");
  const row = (await screen.findByRole("link", { name: "1-1" })).closest("tr");
  if (!row) throw new Error("no row");
  expect(within(row).getByText("भाई बड़ा भाई हूँ")).toBeInTheDocument();
  expect(within(row).getByRole("button", { name: "Play clip 1-1" })).toBeInTheDocument();
  const first = calls.find((c) => c.url.pathname === "/api/v1/clips")?.url.searchParams;
  expect([first?.get("speaker_id"), first?.get("eligible")]).toEqual(["1", "false"]);

  await userEvent.selectOptions(screen.getByLabelText("Status"), "approved");
  await userEvent.type(screen.getByLabelText("Words in the transcript"), "भाई");
  await waitFor(() => expect(router.state.location.search).toContain("q="));
  const params = new URLSearchParams(router.state.location.search);
  expect(Object.fromEntries(params)).toEqual({
    status: "approved",
    speaker: "1",
    ready: "no",
    q: "भाई",
  });
  await userEvent.click(screen.getByRole("button", { name: /Clear filters/ }));
  expect(router.state.location.search).toBe("");
});

test("clips: with a recording picked, only its speakers are offered", async () => {
  sources = [
    { id: 5, file_name: "learn.mp3" },
    { id: 6, file_name: "talk.mp3" },
  ];
  speakers = [
    speaker({}),
    speaker({ id: 2, key: "spk_002", recordings: ["talk.mp3"] }),
    speaker({ id: 3, key: "spk_003", recordings: ["learn.mp3", "talk.mp3"] }),
  ];
  const router = renderAt("/clips?speaker=1");
  const voices = () =>
    within(screen.getByLabelText("Speaker"))
      .getAllByRole("option")
      .map((o) => o.textContent);
  await waitFor(() => expect(voices()).toHaveLength(4)); // any, and all three
  await userEvent.selectOptions(await screen.findByLabelText("Recording"), "6");
  expect(voices()).toEqual(["Any speaker in this recording", "spk_002", "spk_003"]);
  // speaker 1 has no clips there: the filter lets it go rather than showing nothing
  expect(Object.fromEntries(new URLSearchParams(router.state.location.search))).toEqual({
    recording: "6",
  });
  await userEvent.selectOptions(screen.getByLabelText("Speaker"), "3");
  await userEvent.selectOptions(screen.getByLabelText("Recording"), "5");
  expect(new URLSearchParams(router.state.location.search).get("speaker")).toBe("3"); // in both
});

test("clips: a page at a time, the page in the URL", async () => {
  clipTotal = 120;
  const router = renderAt("/clips?speaker=1");
  const offsets = () =>
    calls
      .filter((c) => c.url.pathname === "/api/v1/clips")
      .map((c) => [c.url.searchParams.get("limit"), c.url.searchParams.get("offset")]);
  expect(await screen.findByText("Page 1 of 3")).toBeInTheDocument();
  expect(offsets()).toContainEqual(["50", "0"]);
  expect(screen.getByRole("button", { name: /Previous/ })).toBeDisabled();
  await userEvent.click(screen.getByRole("button", { name: /Next/ }));
  expect(await screen.findByText("Page 2 of 3")).toBeInTheDocument();
  expect(offsets()).toContainEqual(["50", "50"]);
  expect(Object.fromEntries(new URLSearchParams(router.state.location.search))).toEqual({
    speaker: "1",
    page: "2",
  });
  // more on a page: back to the first one, at that size
  await userEvent.selectOptions(screen.getByLabelText("Clips per page"), "100");
  expect(await screen.findByText("Page 1 of 2")).toBeInTheDocument();
  expect(offsets()).toContainEqual(["100", "0"]);
  expect(Object.fromEntries(new URLSearchParams(router.state.location.search))).toEqual({
    speaker: "1",
    per: "100",
  });
  // a new filter starts again at the first page, keeping the page size
  await userEvent.click(screen.getByRole("button", { name: /Next/ }));
  await userEvent.selectOptions(screen.getByLabelText("Status"), "approved");
  const after = new URLSearchParams(router.state.location.search);
  expect([after.get("page"), after.get("per")]).toEqual([null, "100"]);
});

test("create a named speaker from the Speakers page before uploading audio", async () => {
  renderAt("/speakers");
  await userEvent.click(screen.getByRole("button", { name: "Create speaker" }));
  expect(screen.getByRole("button", { name: "Save speaker" })).toBeDisabled();
  await userEvent.type(screen.getByLabelText("Speaker name"), "  Meera  ");
  await userEvent.click(screen.getByRole("button", { name: "Save speaker" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  expect(await screen.findByDisplayValue("Meera")).toBeInTheDocument();
  expect(calls.find((c) => c.method === "POST")?.body).toEqual({ name: "Meera" });
  await userEvent.click(screen.getByRole("button", { name: "Create speaker" }));
  await userEvent.type(screen.getByLabelText("Speaker name"), "Meera");
  await userEvent.click(screen.getByRole("button", { name: "Save speaker" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("already exists");
  expect(screen.getByRole("dialog")).toBeInTheDocument();
});
