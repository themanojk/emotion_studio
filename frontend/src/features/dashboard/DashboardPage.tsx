import {
  AudioLinesIcon,
  BadgeCheckIcon,
  CircleDashedIcon,
  FileAudioIcon,
  GraduationCapIcon,
  ListChecksIcon,
  SparklesIcon,
  type LucideIcon,
} from "lucide-react";
import { Link } from "react-router";

import { useStats } from "@/api/hooks";
import { EmptyState } from "@/components/EmptyState";
import { LabelSwatch } from "@/components/LabelSwatch";
import { PageHeader } from "@/components/PageHeader";
import { QueryState } from "@/components/QueryState";
import { ReviewStatusBadge } from "@/components/ReviewStatusBadge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { duration, labelName } from "@/lib/format";

type Kpi = { label: string; value: string; hint: string; icon: LucideIcon; accent?: boolean };

/** Dataset numbers counted the way the collection rules ask: raw, candidate, approved and
 * unreviewed time separately; per label, the union of reviewed intervals (never double counted). */
export function DashboardPage() {
  const { data, isPending, error } = useStats();
  const kpis: Kpi[] = data
    ? [
        {
          label: "Raw recordings",
          value: duration(data.raw_source_hours),
          hint: `${data.sources} recording${data.sources === 1 ? "" : "s"} in the library`,
          icon: FileAudioIcon,
        },
        {
          label: "Candidate clips",
          value: duration(data.candidate_hours),
          hint: `${data.clips} clip${data.clips === 1 ? "" : "s"} cut by the pipeline`,
          icon: AudioLinesIcon,
        },
        {
          label: "Approved",
          value: duration(data.approved_hours),
          hint: "Reviewed and approved by a listener",
          icon: BadgeCheckIcon,
        },
        {
          label: "Unreviewed",
          value: duration(data.unreviewed_hours),
          hint: "Unknown, not neutral, until reviewed",
          icon: CircleDashedIcon,
        },
        {
          label: "Training eligible",
          value: duration(data.training_eligible_hours),
          hint: `${data.training_eligible_clips} clip${data.training_eligible_clips === 1 ? "" : "s"} pass every gate`,
          icon: GraduationCapIcon,
          accent: true,
        },
      ]
    : [];

  return (
    <section aria-labelledby="dash-title" className="space-y-6">
      <PageHeader
        id="dash-title"
        title="Dataset"
        description="Hours per review state and delivery label, counted from reviewed intervals only."
        actions={
          <Button asChild>
            <Link to="/review">
              <ListChecksIcon aria-hidden /> Open review queue
            </Link>
          </Button>
        }
      />
      <QueryState
        isPending={isPending}
        error={error}
        skeleton={
          <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-5">
            {Array.from({ length: 5 }, (_, i) => (
              <Skeleton key={i} className="h-28" />
            ))}
          </div>
        }
      >
        {data && (
          <>
            <dl className="grid gap-4 sm:grid-cols-2 xl:grid-cols-5">
              {kpis.map((k) => (
                <Card
                  key={k.label}
                  size="sm"
                  className={k.accent ? "bg-primary/5 ring-primary/25" : undefined}
                >
                  <CardContent className="space-y-2">
                    <div className="flex items-center justify-between gap-2">
                      <dt className="text-xs font-medium tracking-wide text-muted-foreground uppercase">
                        {k.label}
                      </dt>
                      <k.icon
                        aria-hidden
                        className={
                          k.accent ? "size-4 text-primary" : "size-4 text-muted-foreground"
                        }
                      />
                    </div>
                    <dd className="text-2xl font-semibold tracking-tight tabular-nums">
                      {k.value}
                    </dd>
                    <p className="text-xs text-muted-foreground">{k.hint}</p>
                  </CardContent>
                </Card>
              ))}
            </dl>

            {data.clips === 0 ? (
              <Card>
                <EmptyState icon={SparklesIcon} title="No clips yet">
                  Add a recording and run <code>emotion-clips build</code> to find laughter moments.
                  They show up here and in the review queue.
                </EmptyState>
              </Card>
            ) : (
              <>
                <div className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
                  <span>Clips by review status:</span>
                  <ul className="flex flex-wrap gap-2" aria-label="Clips by review status">
                    {Object.entries(data.clips_by_review_status).map(([status, n]) => (
                      <li key={status} className="flex items-center gap-1.5">
                        <ReviewStatusBadge status={status} />
                        <span className="font-medium text-foreground tabular-nums">{n}</span>
                      </li>
                    ))}
                  </ul>
                </div>
                <div className="grid gap-4 lg:grid-cols-2">
                  <Card>
                    <CardHeader>
                      <CardTitle>Reviewed time per delivery label</CardTitle>
                      <CardDescription>
                        The union of reviewed spans; time without a span is unknown.
                      </CardDescription>
                    </CardHeader>
                    <CardContent>
                      <Table>
                        <TableHeader>
                          <TableRow>
                            <TableHead>Delivery label</TableHead>
                            <TableHead className="text-right">Reviewed</TableHead>
                            <TableHead className="text-right">Approved</TableHead>
                          </TableRow>
                        </TableHeader>
                        <TableBody>
                          {Object.entries(data.labels).map(([label, v]) => (
                            <TableRow key={label}>
                              <TableCell>
                                <span className="flex items-center gap-2">
                                  <LabelSwatch label={label} />
                                  {labelName(label)}
                                </span>
                              </TableCell>
                              <TableCell className="text-right tabular-nums">
                                {duration(v.reviewed_hours)}
                              </TableCell>
                              <TableCell className="text-right tabular-nums">
                                {duration(v.approved_hours)}
                              </TableCell>
                            </TableRow>
                          ))}
                        </TableBody>
                      </Table>
                    </CardContent>
                  </Card>
                  <Card>
                    <CardHeader>
                      <CardTitle>Reviewed time per speaker</CardTitle>
                      <CardDescription>Only speakers a reviewer confirmed.</CardDescription>
                    </CardHeader>
                    <CardContent>
                      {Object.keys(data.by_speaker).length === 0 ? (
                        <p className="py-6 text-center text-sm text-muted-foreground">
                          No confirmed speakers yet.
                        </p>
                      ) : (
                        <Table>
                          <TableHeader>
                            <TableRow>
                              <TableHead>Speaker</TableHead>
                              <TableHead>Label</TableHead>
                              <TableHead className="text-right">Time</TableHead>
                            </TableRow>
                          </TableHeader>
                          <TableBody>
                            {Object.entries(data.by_speaker).flatMap(([speaker, labels]) =>
                              Object.entries(labels).map(([label, hours]) => (
                                <TableRow key={`${speaker}-${label}`}>
                                  <TableCell className="font-mono text-xs">
                                    <span className="block max-w-40 truncate" title={speaker}>
                                      {speaker}
                                    </span>
                                  </TableCell>
                                  <TableCell>
                                    <span className="flex items-center gap-2">
                                      <LabelSwatch label={label} />
                                      {labelName(label)}
                                    </span>
                                  </TableCell>
                                  <TableCell className="text-right tabular-nums">
                                    {duration(hours)}
                                  </TableCell>
                                </TableRow>
                              )),
                            )}
                          </TableBody>
                        </Table>
                      )}
                    </CardContent>
                  </Card>
                </div>
              </>
            )}
          </>
        )}
      </QueryState>
    </section>
  );
}
