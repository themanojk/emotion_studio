import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { TooltipProvider } from "@/components/ui/tooltip";

import { ClipReviewPage } from "./ClipReviewPage";
import { ReviewQueuePage } from "./ReviewQueuePage";
import { findOverlap } from "./spans";
import { clipDetail, clipSummary } from "./test-fixtures";

// wavesurfer draws on a canvas and decodes audio, neither of which jsdom has: a stand-in that
// records the regions the page draws and lets a test fire the plugin's events
const ws = vi.hoisted(() => {
  type Handler = (...args: unknown[]) => void;
  const state = {
    regions: [] as { id: string; start: number; end: number; content: unknown }[],
    pluginHandlers: {} as Record<string, Handler[]>,
    emit(event: string, ...args: unknown[]) {
      state.pluginHandlers[event]?.forEach((h) => h(...args));
    },
  };
  return state;
});

vi.mock("wavesurfer.js", () => ({
  default: {
    create: () => {
      const handlers: Record<string, ((...a: unknown[]) => void)[]> = {};
      queueMicrotask(() => handlers.decode?.forEach((h) => h()));
      return {
        on: (event: string, h: (...a: unknown[]) => void) => {
          (handlers[event] ??= []).push(h);
          return () => undefined;
        },
        destroy: () => undefined,
        setOptions: () => undefined,
        playPause: async () => undefined,
        setTime: () => undefined,
      };
    },
  },
}));

vi.mock("wavesurfer.js/dist/plugins/regions.esm.js", () => ({
  default: {
    create: () => ({
      on: (event: string, h: (...a: unknown[]) => void) => {
        (ws.pluginHandlers[event] ??= []).push(h);
        return () => undefined;
      },
      enableDragSelection: () => () => undefined,
      clearRegions: () => {
        ws.regions = [];
      },
      addRegion: (p: { id: string; start: number; end: number; content: unknown }) => {
        ws.regions.push(p);
        return { ...p, element: document.createElement("div") };
      },
    }),
  },
}));

type Call = { method: string; url: URL; body: unknown };
let calls: Call[] = [];

function serve(handler: (c: Call) => Response | undefined) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (request: Request) => {
      const call = {
        method: request.method,
        url: new URL(request.url),
        body: request.method === "GET" ? undefined : await request.clone().json(),
      };
      calls.push(call);
      return handler(call) ?? new Response("{}", { status: 404 });
    }),
  );
}

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

function renderAt(path: string) {
  const router = createMemoryRouter(
    [
      { path: "/review", element: <ReviewQueuePage /> },
      { path: "/review/:clipId", element: <ClipReviewPage /> },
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
}

beforeEach(() => {
  calls = [];
  ws.regions = [];
  ws.pluginHandlers = {};
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

test("the queue lists clips and filters by status and suggestion", async () => {
  serve((c) =>
    c.url.pathname === "/api/v1/clips"
      ? json({
          total: 1,
          items: [
            clipSummary(
              c.url.searchParams.get("status") === "approved"
                ? { display_number: "1-9", review_status: "approved", training_eligible: true }
                : {},
            ),
          ],
        })
      : undefined,
  );
  renderAt("/review");
  expect(await screen.findByRole("link", { name: "1-1" })).toHaveAttribute("href", "/review/7");
  // by default the queue holds only what still needs a listener
  expect(calls[0]?.url.searchParams.get("status")).toBe("to_review");
  expect(screen.getByRole("cell", { name: "0:17:04" })).toBeInTheDocument();

  await userEvent.click(screen.getByRole("combobox", { name: "Status" }));
  await userEvent.click(await screen.findByRole("option", { name: "Approved" }));
  expect(await screen.findByRole("link", { name: "1-9" })).toHaveAttribute(
    "href",
    "/review/7?status=approved",
  );
  expect(screen.getByText("Eligible")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("combobox", { name: "Laughter suggestion" }));
  await userEvent.click(await screen.findByRole("option", { name: "With a suggestion" }));
  await waitFor(() => expect(calls.at(-1)?.url.searchParams.get("has_suggestion")).toBe("true"));
});

test("the clip page draws the suggestion and the reviewed spans", async () => {
  serve((c) => (c.url.pathname === "/api/v1/clips/7" ? json(clipDetail()) : undefined));
  renderAt("/review/7");
  expect(await screen.findByRole("heading", { name: "Clip 1-1" })).toBeInTheDocument();
  await waitFor(() => expect(ws.regions).toHaveLength(2));
  const [suggestion, span] = ws.regions;
  expect(suggestion).toMatchObject({ start: 4.73, end: 6.33 });
  expect((suggestion?.content as HTMLElement).textContent).toBe("laughter suggestion (PANNs)");
  expect(span).toMatchObject({ start: 0, end: 2, content: "Neutral" });
  expect(screen.getByLabelText("Label for span at 0.00 s")).toHaveValue("neutral");
  expect(screen.getByText(/unknown/)).toBeInTheDocument();
  expect(
    within(screen.getByRole("list", { name: "Open gates" })).getByText("review not approved"),
  ).toBeInTheDocument();
  expect(screen.getByRole("button", { name: /^एक \(low confidence\)/ })).toBeInTheDocument();
});

test("a span drawn over another one is refused in the browser", async () => {
  serve((c) => (c.url.pathname === "/api/v1/clips/7" ? json(clipDetail()) : undefined));
  renderAt("/review/7");
  await waitFor(() => expect(ws.regions).toHaveLength(2));
  ws.emit("region-created", { id: "drag-1", start: 1.5, end: 3, remove: () => undefined });
  expect(await screen.findByText(/Spans cannot overlap/)).toBeInTheDocument();
  expect(screen.getAllByRole("row")).toHaveLength(2); // header + the one saved span

  ws.emit("region-created", { id: "drag-2", start: 3, end: 4, remove: () => undefined });
  expect(await screen.findByText("needs a label")).toBeInTheDocument();
  await userEvent.keyboard("3");
  expect(screen.getByLabelText("Label for span at 3.00 s")).toHaveValue("speaker_laughing_words");
});

test("a save on a stale revision says the clip changed elsewhere", async () => {
  serve((c) => {
    if (c.method === "PUT")
      return json({ detail: "clip 1-1 is at revision 4, you edited revision 3" }, 409);
    return c.url.pathname === "/api/v1/clips/7" ? json(clipDetail()) : undefined;
  });
  renderAt("/review/7");
  const quality = await screen.findByRole("region", { name: "Quality" });
  await userEvent.click(within(quality).getByRole("button", { name: "Save quality checks" }));
  expect(await within(quality).findByRole("alert")).toHaveTextContent(/changed elsewhere/);
  expect(calls.find((c) => c.method === "PUT")?.body).toMatchObject({ revision: 3 });
});

test("a draft has no decision preselected, and a clip without laughter can be marked neutral", async () => {
  const clip = clipDetail();
  clip.record.delivery.reviewed_spans = [];
  clip.record.delivery.machine_suggestions = [];
  serve((c) => (c.url.pathname === "/api/v1/clips/7" ? json(clip) : undefined));
  renderAt("/review/7");
  const decision = await screen.findByRole("region", { name: "Decision" });
  for (const r of within(decision).getAllByRole("radio")) expect(r).not.toBeChecked();
  expect(within(decision).getByRole("button", { name: "Save decision" })).toBeDisabled();
  await userEvent.click(within(decision).getByRole("radio", { name: "Approve" }));
  expect(within(decision).getByRole("button", { name: "Save approval" })).toBeEnabled();

  await userEvent.click(screen.getByRole("button", { name: "Mark the whole clip neutral" }));
  expect(screen.getByLabelText("Label for span at 0.00 s")).toHaveValue("neutral");
});

test("a suggestion pre-fills a span, and A approves the whole review in one step", async () => {
  const clip = clipDetail();
  clip.record.delivery.reviewed_spans = [];
  clip.next_id = 8;
  serve((c) => {
    if (c.method === "PUT" && c.url.pathname === "/api/v1/clips/7/approve")
      return json({
        ...clip,
        record: { ...clip.record, review: { ...clip.record.review, status: "approved" } },
      });
    if (c.url.pathname === "/api/v1/users") return json([]);
    if (c.url.pathname === "/api/v1/clips/7") return json(clip);
    return undefined;
  });
  renderAt("/review/7");
  // no recognised words inside 4.73-6.33 s: guessed as standalone laughter, not yet saved
  expect(await screen.findByLabelText("Label for span at 4.73 s")).toHaveValue(
    "standalone_laughter",
  );
  expect(screen.getByText(/Pre-filled from the laughter suggestion/)).toBeInTheDocument();

  const quick = screen.getByRole("region", { name: "Quick review" });
  expect(within(quick).getByRole("button", { name: /Approve as heard/ })).toBeEnabled();
  await userEvent.keyboard("a");
  await waitFor(() => expect(calls.some((c) => c.method === "PUT")).toBe(true));
  const put = calls.find((c) => c.method === "PUT");
  expect(put?.url.pathname).toBe("/api/v1/clips/7/approve");
  expect(put?.body).toMatchObject({
    revision: 3,
    spans: [{ label: "standalone_laughter", start_s: 4.73, end_s: 6.33 }],
    speaker_id: 1,
    split: "train",
    languages: ["hi", "en"],
  });
  // and moves on to the next clip
  await waitFor(() => expect(calls.some((c) => c.url.pathname === "/api/v1/clips/8")).toBe(true));
});

test("overlap check", () => {
  const s = (key: string, start_s: number, end_s: number) => ({
    key,
    label: null,
    start_s,
    end_s,
    intensity: null,
  });
  expect(findOverlap([s("a", 0, 2), s("b", 2, 3)])).toBeNull();
  expect(findOverlap([s("b", 1.5, 3), s("a", 0, 2)])?.map((x) => x.key)).toEqual(["a", "b"]);
});
