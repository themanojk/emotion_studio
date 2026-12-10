import { CircleCheckBigIcon, HeadphonesIcon, InboxIcon, XIcon } from "lucide-react";
import { Link, useSearchParams } from "react-router";

import { useClips, useExports, type QueueStatus, useProjectSettings } from "@/api/hooks";
import { EligibleBadge } from "@/components/EligibleBadge";
import { Blocking } from "@/components/Blocking";
import { EmptyState } from "@/components/EmptyState";
import { PageHeader } from "@/components/PageHeader";
import { QueryState } from "@/components/QueryState";
import { ReviewStatusBadge } from "@/components/ReviewStatusBadge";
import { TableSkeleton } from "@/components/TableSkeleton";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { hhmmss, labelName } from "@/lib/format";

import { filterFromParams, filterToParams, STATUSES } from "./filter";

const ALL = "all";

/** The review queue: every clip in recording order, filtered by status and laughter suggestion. */
export function ReviewQueuePage() {
  const [params, setParams] = useSearchParams();
  const filter = filterFromParams(params);
  const { data, isPending, error } = useClips(filter);
  const { data: exportsPage } = useExports();
  const spotWaiting = useProjectSettings().data?.spot_checks?.waiting ?? 0;
  const query = filterToParams(filter);
  // the default view is "to review"; anything else counts as a filter the reviewer chose
  const filtered = filter.status !== "to_review" || filter.has_suggestion !== undefined;
  const reset = () => update({ status: "to_review" });

  function update(next: typeof filter) {
    setParams(new URLSearchParams(filterToParams(next).slice(1)));
  }

  return (
    <section aria-labelledby="review-title" className="space-y-6">
      <PageHeader
        id="review-title"
        title="Review"
        description="Clips that still need a listener, in recording order. A clip leaves this list once you save a decision (Approve or Reject); choose “All clips” to see every one."
        actions={
          <div className="flex flex-wrap gap-2">
            {spotWaiting > 0 && (
              <Button asChild variant="outline">
                <Link to="/review/listen?status=spot_check">
                  <HeadphonesIcon aria-hidden /> Spot-check {spotWaiting} clip
                  {spotWaiting === 1 ? "" : "s"}
                </Link>
              </Button>
            )}
            {filter.status === "to_review" && !!data?.total && (
              <Button asChild>
                <Link to="/review/listen">
                  <HeadphonesIcon aria-hidden /> Listen through {data.total} clip
                  {data.total === 1 ? "" : "s"}
                </Link>
              </Button>
            )}
          </div>
        }
      />
      <Card className="gap-0 py-0">
        <div className="flex flex-wrap items-center gap-3 border-b px-4 py-3">
          <Select
            value={filter.status ?? ALL}
            onValueChange={(v) =>
              update({ ...filter, status: v === ALL ? undefined : (v as QueueStatus) })
            }
          >
            <SelectTrigger aria-label="Status" className="w-52">
              <span className="text-muted-foreground">Status:</span>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="to_review">To review</SelectItem>
              <SelectItem value="second_listen">Second listener</SelectItem>
              <SelectItem value="spot_check">Spot check</SelectItem>
              <SelectItem value={ALL}>All clips</SelectItem>
              {STATUSES.map((s) => (
                <SelectItem key={s} value={s}>
                  {labelName(s)}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Select
            value={filter.has_suggestion === undefined ? ALL : filter.has_suggestion ? "yes" : "no"}
            onValueChange={(v) =>
              update({ ...filter, has_suggestion: v === ALL ? undefined : v === "yes" })
            }
          >
            <SelectTrigger aria-label="Laughter suggestion" className="w-60">
              <span className="text-muted-foreground">Suggestion:</span>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={ALL}>Any</SelectItem>
              <SelectItem value="yes">With a suggestion</SelectItem>
              <SelectItem value="no">Without</SelectItem>
            </SelectContent>
          </Select>
          {filtered && (
            <Button variant="ghost" size="sm" onClick={reset}>
              <XIcon aria-hidden /> Back to “to review”
            </Button>
          )}
          {data && (
            <p className="ml-auto text-sm text-muted-foreground" aria-live="polite">
              {data.total} clip{data.total === 1 ? "" : "s"}
            </p>
          )}
        </div>
        <QueryState isPending={isPending} error={error} skeleton={<TableSkeleton />}>
          {data?.total === 0 && filter.status === "to_review" && !filter.has_suggestion ? (
            <div className="space-y-4">
              <EmptyState
                icon={CircleCheckBigIcon}
                title={
                  Object.keys(exportsPage?.blocking ?? {}).length
                    ? "Your part of the review is done"
                    : "All caught up"
                }
              >
                Every clip has a decision. Choose “All clips” or “Approved” above to see them.
              </EmptyState>
              {exportsPage && <Blocking blocking={exportsPage.blocking} />}
            </div>
          ) : data?.total === 0 ? (
            <EmptyState
              icon={InboxIcon}
              title={filtered ? "No clips match these filters" : "Nothing to review yet"}
              action={
                filtered && (
                  <Button variant="outline" size="sm" onClick={reset}>
                    Back to “to review”
                  </Button>
                )
              }
            >
              {filtered ? (
                "Try another status or suggestion filter."
              ) : (
                <>
                  Build clips with <code>emotion-clips build</code>.
                </>
              )}
            </EmptyState>
          ) : (
            <Table>
              <TableHeader>
                <TableRow className="bg-muted/40 hover:bg-muted/40">
                  <TableHead className="pl-4">Clip</TableHead>
                  <TableHead>Recording</TableHead>
                  <TableHead>At</TableHead>
                  <TableHead className="text-right">Length</TableHead>
                  <TableHead>Status</TableHead>
                  <TableHead className="text-right">Suggestions</TableHead>
                  <TableHead className="text-right">Spans</TableHead>
                  <TableHead className="pr-4">Draft text</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {data?.items.map((c) => (
                  // the clip link covers the whole row, so a click anywhere opens it
                  <TableRow key={c.id} className="relative cursor-pointer">
                    <TableCell className="pl-4 font-semibold">
                      <Link
                        className="rounded-sm text-primary after:absolute after:inset-0 after:content-[''] hover:underline focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
                        to={`/review/${c.id}${query}`}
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
                      <span className="flex flex-wrap gap-1">
                        <ReviewStatusBadge status={c.review_status} />
                        {c.training_eligible && <EligibleBadge />}
                      </span>
                    </TableCell>
                    <TableCell className="text-right tabular-nums">
                      {c.suggestions > 0 ? (
                        <Badge variant="outline" className="border-suggestion/60 tabular-nums">
                          {c.suggestions}
                        </Badge>
                      ) : (
                        <span className="text-muted-foreground">0</span>
                      )}
                    </TableCell>
                    <TableCell className="text-right tabular-nums">{c.reviewed_spans}</TableCell>
                    <TableCell
                      className="max-w-md truncate pr-4 text-muted-foreground"
                      lang="hi"
                      title={c.draft_text}
                    >
                      {c.draft_text}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </QueryState>
      </Card>
    </section>
  );
}
