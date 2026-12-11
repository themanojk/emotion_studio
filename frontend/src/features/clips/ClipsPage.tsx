import { AudioLinesIcon, ChevronLeftIcon, ChevronRightIcon, SearchIcon, XIcon } from "lucide-react";
import { useEffect, useState } from "react";
import { useSearchParams } from "react-router";

import { useClips, useSources, useSpeakers, type ClipFilter, type QueueStatus } from "@/api/hooks";
import { EmptyState } from "@/components/EmptyState";
import { PageHeader } from "@/components/PageHeader";
import { QueryState } from "@/components/QueryState";
import { TableSkeleton } from "@/components/TableSkeleton";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { NativeSelect, NativeSelectOption } from "@/components/ui/native-select";
import { labelName, speakerName } from "@/lib/format";

import { ClipTable } from "./ClipTable";
import { clipsFilter, clipsParams } from "./params";

const STATUS_OPTIONS: { value: QueueStatus; label: string }[] = [
  { value: "approved", label: "Approved" },
  { value: "second_listen", label: "Waiting for a second listener" },
  { value: "spot_check", label: "Machine-approved, picked for a spot check" },
  { value: "draft", label: labelName("draft") },
  { value: "needs_correction", label: labelName("needs_correction") },
  { value: "rejected", label: labelName("rejected") },
];

const PAGE_SIZES = [25, 50, 100, 200];
const FEWEST = 25; // the smallest page: fewer clips than this need no pager
const PAGE_SIZE = 50;

/** Every clip in the library: filter by status, speaker, recording, readiness or words; play
 * one in place, or open it. */
export function ClipsPage() {
  const [params, setParams] = useSearchParams();
  const filter = clipsFilter(params);
  // ?page=N alongside the filters; a new filter starts again at page 1 (clipsParams drops it)
  const page = Math.max(1, Number(params.get("page")) || 1);
  // ?per=N: clips on a page, one of PAGE_SIZES
  const per = PAGE_SIZES.find((n) => n === Number(params.get("per"))) ?? PAGE_SIZE;
  const { data, isPending, error } = useClips(filter, { limit: per, offset: (page - 1) * per });
  const pages = Math.max(1, Math.ceil((data?.total ?? 0) / per));
  const first = (page - 1) * per + 1;
  const last = (page - 1) * per + (data?.items.length ?? 0);

  // past the last page (fewer clips now, or an old link): the last one
  useEffect(() => {
    if (data && page > pages) goTo(pages);
  });

  function goTo(n: number) {
    const next = new URLSearchParams(params);
    if (n > 1) next.set("page", String(n));
    else next.delete("page");
    setParams(next, { replace: true });
    window.scrollTo({ top: 0 });
  }
  const { data: speakers } = useSpeakers();
  const { data: sources } = useSources();
  const [text, setText] = useState(filter.text ?? "");
  const filtered = Object.keys(filter).length > 0;

  function update(next: ClipFilter) {
    const p = clipsParams(next); // a new filter starts again at page 1, at the same page size
    if (params.get("per")) p.set("per", String(per));
    setParams(p, { replace: true });
  }

  function perPage(n: number) {
    const next = new URLSearchParams(params);
    next.delete("page");
    if (n !== PAGE_SIZE) next.set("per", String(n));
    else next.delete("per");
    setParams(next, { replace: true });
  }

  // search as you type, once typing pauses
  useEffect(() => {
    if ((filter.text ?? "") === text.trim()) return;
    const id = setTimeout(() => update({ ...filter, text: text.trim() || undefined }), 300);
    return () => clearTimeout(id);
  });

  const pick = (v: string) => (v === "" ? undefined : Number(v));
  // with a recording picked, only the voices that have clips in it
  const chosen = sources?.find((s) => s.id === filter.source_id);
  const inRecording = chosen
    ? speakers?.filter((sp) => sp.recordings.includes(chosen.file_name))
    : speakers;

  return (
    <section aria-labelledby="clips-title" className="space-y-6">
      <PageHeader
        id="clips-title"
        title="Clips"
        description="Every clip in the library. Play one here, or open it to review or change it."
      />
      <Card className="gap-0 py-0">
        <div className="flex flex-wrap items-center gap-3 border-b px-4 py-3">
          <div className="relative">
            <SearchIcon
              aria-hidden
              className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground"
            />
            <Input
              type="search"
              aria-label="Words in the transcript"
              placeholder="Words in the transcript"
              className="h-9 w-60 pl-8"
              value={text}
              onChange={(e) => setText(e.target.value)}
            />
          </div>
          <NativeSelect
            aria-label="Status"
            value={filter.status ?? ""}
            onChange={(e) =>
              update({
                ...filter,
                status: (e.target.value || undefined) as QueueStatus | undefined,
              })
            }
          >
            <NativeSelectOption value="">Any status</NativeSelectOption>
            {STATUS_OPTIONS.map((o) => (
              <NativeSelectOption key={o.value} value={o.value}>
                {o.label}
              </NativeSelectOption>
            ))}
          </NativeSelect>
          <NativeSelect
            aria-label="Training-ready"
            value={filter.eligible === undefined ? "" : filter.eligible ? "yes" : "no"}
            onChange={(e) =>
              update({
                ...filter,
                eligible: e.target.value === "" ? undefined : e.target.value === "yes",
              })
            }
          >
            <NativeSelectOption value="">Ready or not</NativeSelectOption>
            <NativeSelectOption value="yes">Training-ready</NativeSelectOption>
            <NativeSelectOption value="no">Not training-ready</NativeSelectOption>
          </NativeSelect>
          {(sources?.length ?? 0) > 1 && (
            <NativeSelect
              aria-label="Recording"
              value={filter.source_id ?? ""}
              onChange={(e) => {
                // a speaker with no clips in the recording picked would show nothing: let it go
                const source_id = pick(e.target.value);
                const name = sources?.find((s) => s.id === source_id)?.file_name;
                const keep =
                  name === undefined ||
                  speakers?.some(
                    (sp) => sp.id === filter.speaker_id && sp.recordings.includes(name),
                  );
                update({ ...filter, source_id, speaker_id: keep ? filter.speaker_id : undefined });
              }}
            >
              <NativeSelectOption value="">Any recording</NativeSelectOption>
              {sources?.map((s) => (
                <NativeSelectOption key={s.id} value={s.id}>
                  {s.file_name}
                </NativeSelectOption>
              ))}
            </NativeSelect>
          )}
          <NativeSelect
            aria-label="Speaker"
            value={filter.speaker_id ?? ""}
            onChange={(e) => update({ ...filter, speaker_id: pick(e.target.value) })}
          >
            <NativeSelectOption value="">
              {chosen ? "Any speaker in this recording" : "Any speaker"}
            </NativeSelectOption>
            {inRecording?.map((sp) => (
              <NativeSelectOption key={sp.id} value={sp.id}>
                {speakerName(sp)}
              </NativeSelectOption>
            ))}
          </NativeSelect>
          {filtered && (
            <Button
              variant="ghost"
              size="sm"
              onClick={() => {
                setText("");
                update({});
              }}
            >
              <XIcon aria-hidden /> Clear filters
            </Button>
          )}
          {data && (
            <p className="ml-auto text-sm text-muted-foreground" aria-live="polite">
              {data.total > data.items.length && data.items.length > 0
                ? `${first}–${last} of ${data.total} clips`
                : `${data.total} clip${data.total === 1 ? "" : "s"}`}
            </p>
          )}
        </div>
        <QueryState isPending={isPending} error={error} skeleton={<TableSkeleton />}>
          {data?.total === 0 ? (
            <EmptyState
              icon={AudioLinesIcon}
              title={filtered ? "No clips match these filters" : "No clips yet"}
            >
              {filtered
                ? "Try another filter, or clear them."
                : "Upload a recording in Library, answer its moments and build clips."}
            </EmptyState>
          ) : (
            <>
              <ClipTable items={data?.items ?? []} />
              {(data?.total ?? 0) > FEWEST && (
                <nav
                  aria-label="Pages"
                  className="flex items-center justify-end gap-2 border-t px-4 py-3 text-sm"
                >
                  <label className="mr-auto flex items-center gap-2 text-muted-foreground">
                    Show
                    <NativeSelect
                      size="sm"
                      aria-label="Clips per page"
                      value={per}
                      onChange={(e) => perPage(Number(e.target.value))}
                    >
                      {PAGE_SIZES.map((n) => (
                        <NativeSelectOption key={n} value={n}>
                          {n}
                        </NativeSelectOption>
                      ))}
                    </NativeSelect>
                    per page
                  </label>
                  <Button
                    variant="outline"
                    size="sm"
                    disabled={page <= 1}
                    onClick={() => goTo(page - 1)}
                  >
                    <ChevronLeftIcon aria-hidden /> Previous
                  </Button>
                  <span className="text-muted-foreground" aria-live="polite">
                    Page {Math.min(page, pages)} of {pages}
                  </span>
                  <Button
                    variant="outline"
                    size="sm"
                    disabled={page >= pages}
                    onClick={() => goTo(page + 1)}
                  >
                    Next <ChevronRightIcon aria-hidden />
                  </Button>
                </nav>
              )}
            </>
          )}
        </QueryState>
      </Card>
    </section>
  );
}
