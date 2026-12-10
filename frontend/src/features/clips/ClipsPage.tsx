import { AudioLinesIcon, SearchIcon, XIcon } from "lucide-react";
import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router";

import { clipAudioUrl } from "@/api/client";
import { useClips, useSources, useSpeakers, type ClipFilter, type QueueStatus } from "@/api/hooks";
import { EligibleBadge } from "@/components/EligibleBadge";
import { EmptyState } from "@/components/EmptyState";
import { PageHeader } from "@/components/PageHeader";
import { PlayButton } from "@/components/PlayButton";
import { QueryState } from "@/components/QueryState";
import { ReviewStatusBadge } from "@/components/ReviewStatusBadge";
import { TableSkeleton } from "@/components/TableSkeleton";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { NativeSelect, NativeSelectOption } from "@/components/ui/native-select";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { hhmmss, labelName, speakerName } from "@/lib/format";

import { clipsFilter, clipsParams } from "./params";

const STATUS_OPTIONS: { value: QueueStatus; label: string }[] = [
  { value: "approved", label: "Approved" },
  { value: "second_listen", label: "Waiting for a second listener" },
  { value: "spot_check", label: "Machine-approved, picked for a spot check" },
  { value: "draft", label: labelName("draft") },
  { value: "needs_correction", label: labelName("needs_correction") },
  { value: "rejected", label: labelName("rejected") },
];

/** Every clip in the library: filter by status, speaker, recording, readiness or words; play
 * one in place, or open it. */
export function ClipsPage() {
  const [params, setParams] = useSearchParams();
  const filter = clipsFilter(params);
  const { data, isPending, error } = useClips(filter);
  const { data: speakers } = useSpeakers();
  const { data: sources } = useSources();
  const [text, setText] = useState(filter.text ?? "");
  const filtered = Object.keys(filter).length > 0;

  function update(next: ClipFilter) {
    setParams(clipsParams(next), { replace: true });
  }

  // search as you type, once typing pauses
  useEffect(() => {
    if ((filter.text ?? "") === text.trim()) return;
    const id = setTimeout(() => update({ ...filter, text: text.trim() || undefined }), 300);
    return () => clearTimeout(id);
  });

  const pick = (v: string) => (v === "" ? undefined : Number(v));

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
          <NativeSelect
            aria-label="Speaker"
            value={filter.speaker_id ?? ""}
            onChange={(e) => update({ ...filter, speaker_id: pick(e.target.value) })}
          >
            <NativeSelectOption value="">Any speaker</NativeSelectOption>
            {speakers?.map((sp) => (
              <NativeSelectOption key={sp.id} value={sp.id}>
                {speakerName(sp)}
              </NativeSelectOption>
            ))}
          </NativeSelect>
          {(sources?.length ?? 0) > 1 && (
            <NativeSelect
              aria-label="Recording"
              value={filter.source_id ?? ""}
              onChange={(e) => update({ ...filter, source_id: pick(e.target.value) })}
            >
              <NativeSelectOption value="">Any recording</NativeSelectOption>
              {sources?.map((s) => (
                <NativeSelectOption key={s.id} value={s.id}>
                  {s.file_name}
                </NativeSelectOption>
              ))}
            </NativeSelect>
          )}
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
              {data.total} clip{data.total === 1 ? "" : "s"}
              {data.total > data.items.length && ` (first ${data.items.length} shown)`}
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
            <Table>
              <TableHeader>
                <TableRow className="bg-muted/40 hover:bg-muted/40">
                  <TableHead className="w-12 pl-4">
                    <span className="sr-only">Play</span>
                  </TableHead>
                  <TableHead>Clip</TableHead>
                  <TableHead>Recording</TableHead>
                  <TableHead>At</TableHead>
                  <TableHead className="text-right">Length</TableHead>
                  <TableHead>Speaker</TableHead>
                  <TableHead>Status</TableHead>
                  <TableHead className="pr-4">Text</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {data?.items.map((c) => {
                  const text = c.verbatim_text ?? c.draft_text;
                  return (
                    <TableRow key={c.id} className="relative">
                      <TableCell className="pl-4">
                        <PlayButton
                          src={clipAudioUrl(c.id, "wav")}
                          label={`clip ${c.display_number}`}
                        />
                      </TableCell>
                      <TableCell className="font-semibold">
                        <Link
                          className="rounded-sm text-primary after:absolute after:inset-0 after:content-[''] hover:underline focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
                          to={`/review/${c.id}?status=all`}
                        >
                          {c.display_number}
                        </Link>
                      </TableCell>
                      <TableCell className="text-muted-foreground">
                        <span className="block max-w-64 truncate" title={c.source_file}>
                          {c.source_file}
                        </span>
                      </TableCell>
                      <TableCell className="tabular-nums">{hhmmss(c.start_s)}</TableCell>
                      <TableCell className="text-right tabular-nums">
                        {c.duration_s.toFixed(1)} s
                      </TableCell>
                      <TableCell>
                        {c.proposed_speaker ? (
                          <span className={c.speaker_confirmed ? "" : "text-muted-foreground"}>
                            {speakerName(c.proposed_speaker)}
                            {!c.speaker_confirmed && <span className="text-xs"> (proposed)</span>}
                          </span>
                        ) : (
                          <span className="text-muted-foreground">—</span>
                        )}
                      </TableCell>
                      <TableCell>
                        <span className="flex flex-wrap gap-1">
                          <ReviewStatusBadge status={c.review_status} />
                          {c.training_eligible && <EligibleBadge />}
                        </span>
                      </TableCell>
                      <TableCell
                        className={`max-w-md truncate pr-4 ${c.verbatim_text ? "" : "text-muted-foreground"}`}
                        lang="hi"
                        title={text}
                      >
                        {text}
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          )}
        </QueryState>
      </Card>
    </section>
  );
}
