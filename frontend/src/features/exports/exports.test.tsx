import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { TooltipProvider } from "@/components/ui/tooltip";

import { LibraryPage } from "../library/LibraryPage";
import { ExportsPage } from "./ExportsPage";

vi.mock("@/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/client")>();
  return {
    ...actual,
    uploadWithProgress: (request: Request, _body: FormData, progress: (value: number) => void) => {
      progress(100);
      return globalThis.fetch(request);
    },
  };
});

type Call = { method: string; path: string; body: unknown };
// SHA-256 of the bytes "KNOWN": a file the library already has
const KNOWN = "04472bcb3649fa65cbe169a7966b6bbdadd645dc820bab126473d72171dcb879";
let calls: Call[] = [];

const json = (b: unknown, status = 200) =>
  new Response(JSON.stringify(b), { status, headers: { "Content-Type": "application/json" } });

beforeEach(() => {
  calls = [];
  vi.stubGlobal("location", { ...window.location, assign: vi.fn() });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (request: Request) => {
      const path = new URL(request.url).pathname;
      const type = request.headers.get("content-type") ?? "";
      const body =
        request.method === "GET"
          ? undefined
          : type.startsWith("multipart/")
            ? await request.clone().text()
            : await request.clone().json();
      calls.push({ method: request.method, path, body });
      if (path === "/api/v1/exports" && request.method === "GET")
        return json({
          exports: [],
          counts: { eligible: 0, approved: 8, all: 11 },
          blocking: { "rights not approved": 8, "expressive span needs a second listener": 7 },
        });
      if (path === "/api/v1/exports")
        return json(
          {
            id: 4,
            name: "littra-default-approved-x",
            created_at: "2026-12-10T06:00:00Z",
            scope: "approved",
            clip_count: 8,
            minutes: 1.4,
            schema_version: "aayam-expressive-1.0",
          },
          201,
        );
      if (path === "/api/v1/project-settings" && request.method === "GET")
        return json({ project: "default", require_second_listener: true, auto_approve: false });
      if (path === "/api/v1/project-settings")
        return json({
          project: "default",
          require_second_listener: false,
          auto_approve: true,
          clips_changed: 8,
          clips_approved: 25,
          clips_left: {},
        });
      if (path === "/api/v1/sources" && request.method === "GET") return json([]);
      if (path === "/api/v1/sources/check")
        return json({
          source:
            (body as { sha256: string }).sha256 === KNOWN ? { id: 7, file_name: "old.mp3" } : null,
        });
      if (path === "/api/v1/speakers")
        return json([{ id: 5, key: "spk_1", name: "Zakir", clips: 25, confirmed: 25 }]);
      if (path === "/api/v1/sources")
        return json(
          {
            source: { id: 2, file_name: "talk.mp3" },
            created: true,
            scan: null,
          },
          201,
        );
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
      { path: "/exports", element: <ExportsPage /> },
      { path: "/library", element: <LibraryPage /> },
      { path: "/library/:id", element: <p>recording page</p> },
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

test("export: nothing training-ready yet, so choose Approved, export, and download", async () => {
  renderAt("/exports");
  expect(await screen.findByRole("button", { name: /Export 0 clips/ })).toBeDisabled();
  expect(await screen.findByText(/rights for the recording are not set/)).toBeInTheDocument();
  expect(screen.getAllByRole("link", { name: "Fix" })[1]).toHaveAttribute(
    "href",
    "/review?status=second_listen",
  );
  await userEvent.selectOptions(screen.getByLabelText("Clips"), "approved");
  await userEvent.click(screen.getByRole("button", { name: /Export 8 clips and download/ }));
  await waitFor(() =>
    expect(window.location.assign).toHaveBeenCalledWith("/api/v1/exports/4/download"),
  );
  expect(calls.find((c) => c.method === "POST")?.body).toEqual({ scope: "approved" });
});

test("upload sends the file and opens the recording's page", async () => {
  const append = vi.spyOn(FormData.prototype, "append");
  renderAt("/library");
  await userEvent.click(screen.getByRole("button", { name: "Upload recordings" }));
  await userEvent.selectOptions(screen.getByLabelText("Recording source"), "other");
  const file = new File(["RIFF"], "talk.mp3", { type: "audio/mpeg" });
  await userEvent.upload(await screen.findByLabelText("Recordings to upload"), file);
  await userEvent.click(screen.getByRole("button", { name: "Upload" }));
  expect(await screen.findByText("recording page")).toBeInTheDocument();
  const check = calls.find((c) => c.path === "/api/v1/sources/check")?.body as { sha256: string };
  // the SHA-256 of "RIFF", worked out in the browser before anything is sent
  expect(check.sha256).toBe("a40ff3d5900fb7698b8c865041347cb49eccedc8f93945f89629ad104aaecce4");
  const sent = calls.find((c) => c.path === "/api/v1/sources" && c.method === "POST")
    ?.body as string;
  // Inspect the serialized multipart payload without crossing jsdom/Node File brands.
  expect(sent).toContain('name="permission"');
  expect(sent).toContain("true");
  expect(sent).toContain('name="file"');
  expect(sent).toContain("Content-Type: audio/mpeg");
  // jsdom files cannot round-trip through Node multipart decoding; verify the original File
  // reaches FormData unchanged, and verify the actual serialized permission field above.
  expect(append).toHaveBeenCalledWith("file", file);
});

test("export only one speaker's clips", async () => {
  renderAt("/exports");
  await screen.findByRole("option", { name: "Zakir" });
  await userEvent.selectOptions(screen.getByLabelText("Speaker"), "5");
  await userEvent.selectOptions(screen.getByLabelText("Clips"), "approved");
  await userEvent.click(await screen.findByRole("button", { name: /Export 8 clips and download/ }));
  await waitFor(() =>
    expect(calls.find((c) => c.method === "POST")?.body).toEqual({
      scope: "approved",
      speaker_id: 5,
    }),
  );
});

test("the second listener can be waived for the project", async () => {
  renderAt("/exports");
  const box = await screen.findByRole("checkbox", {
    name: "Laughing clips need a second listener",
  });
  expect(box).toBeChecked();
  await userEvent.click(box);
  await waitFor(() =>
    expect(
      calls.find((c) => c.path === "/api/v1/project-settings" && c.method === "PUT")?.body,
    ).toEqual({
      require_second_listener: false,
    }),
  );
});

test("the machine can approve new clips for the project", async () => {
  renderAt("/exports");
  const box = await screen.findByRole("checkbox", { name: "Approve new clips automatically" });
  expect(box).not.toBeChecked();
  await userEvent.click(box);
  await waitFor(() =>
    expect(
      calls.find((c) => c.path === "/api/v1/project-settings" && c.method === "PUT")?.body,
    ).toEqual({ auto_approve: true }),
  );
});

test("several recordings upload one after another and you stay in Library", async () => {
  renderAt("/library");
  await userEvent.click(screen.getByRole("button", { name: "Upload recordings" }));
  await userEvent.selectOptions(screen.getByLabelText("Recording source"), "other");
  const files = ["a.mp3", "b.mp3"].map((n) => new File(["RIFF"], n, { type: "audio/mpeg" }));
  await userEvent.upload(await screen.findByLabelText("Recordings to upload"), files);
  await userEvent.click(screen.getByRole("button", { name: "Upload" }));
  await waitFor(() =>
    expect(calls.filter((c) => c.path === "/api/v1/sources" && c.method === "POST")).toHaveLength(
      2,
    ),
  );
  expect(screen.queryByText("recording page")).not.toBeInTheDocument();
});

test("a recording already in the library is recognised before it is sent", async () => {
  renderAt("/library");
  await userEvent.click(screen.getByRole("button", { name: "Upload recordings" }));
  await userEvent.selectOptions(screen.getByLabelText("Recording source"), "other");
  const file = new File(["KNOWN"], "again.mp3", { type: "audio/mpeg" });
  await userEvent.upload(await screen.findByLabelText("Recordings to upload"), file);
  await userEvent.click(screen.getByRole("button", { name: "Upload" }));
  expect(await screen.findByText(/already been uploaded \(recording #7/)).toBeInTheDocument();
  expect(calls.filter((c) => c.path === "/api/v1/sources" && c.method === "POST")).toHaveLength(0);
});
