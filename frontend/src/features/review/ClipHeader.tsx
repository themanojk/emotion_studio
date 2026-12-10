import { ArrowLeftIcon, ChevronLeftIcon, ChevronRightIcon } from "lucide-react";
import { Link } from "react-router";

import type { ClipDetail } from "@/api/hooks";
import { EligibleBadge } from "@/components/EligibleBadge";
import { PageHeader } from "@/components/PageHeader";
import { ReviewStatusBadge } from "@/components/ReviewStatusBadge";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Kbd } from "@/components/ui/kbd";
import { hhmmss } from "@/lib/format";

type Props = { clip: ClipDetail; query: string };

/** Which clip this is, where it comes from, its state, and the way to its neighbours. */
export function ClipHeader({ clip, query }: Props) {
  const rec = clip.record;
  return (
    <div className="space-y-3">
      <Button asChild variant="ghost" size="sm" className="-ml-2 text-muted-foreground">
        <Link to={`/review${query}`}>
          <ArrowLeftIcon aria-hidden /> Queue
        </Link>
      </Button>
      <PageHeader
        title={`Clip ${rec.display_number}`}
        meta={
          <>
            <ReviewStatusBadge status={rec.review.status} />
            <Badge variant="outline" className="font-normal text-muted-foreground">
              revision {rec.review.revision}
            </Badge>
            {clip.eligibility_problems.length === 0 && <EligibleBadge />}
          </>
        }
        description={
          <>
            {rec.source.file_name} · {hhmmss(rec.source.start_seconds)}–
            {hhmmss(rec.source.end_seconds)} ({rec.audio.duration_seconds.toFixed(2)} s) ·{" "}
            <code className="font-mono text-xs">{rec.clip_id}</code>
          </>
        }
        actions={
          <>
            {clip.prev_id != null ? (
              <Button asChild variant="outline">
                <Link to={`/review/${clip.prev_id}${query}`} aria-keyshortcuts="P">
                  <ChevronLeftIcon aria-hidden /> Previous <Kbd>P</Kbd>
                </Link>
              </Button>
            ) : (
              <Button variant="outline" disabled>
                <ChevronLeftIcon aria-hidden /> Previous
              </Button>
            )}
            {clip.next_id != null ? (
              <Button asChild variant="outline">
                <Link to={`/review/${clip.next_id}${query}`} aria-keyshortcuts="N">
                  Next <Kbd>N</Kbd> <ChevronRightIcon aria-hidden />
                </Link>
              </Button>
            ) : (
              <Button variant="outline" disabled>
                Next <ChevronRightIcon aria-hidden />
              </Button>
            )}
          </>
        }
      />
    </div>
  );
}
