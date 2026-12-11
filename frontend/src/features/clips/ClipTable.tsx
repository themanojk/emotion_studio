import { CopyIcon } from "lucide-react";
import { toast } from "sonner";
import { Link } from "react-router";

import { clipAudioUrl } from "@/api/client";
import { getClipAudioLink, type useClips } from "@/api/hooks";
import { EligibleBadge } from "@/components/EligibleBadge";
import { Button } from "@/components/ui/button";
import { PlayButton } from "@/components/PlayButton";
import { ReviewStatusBadge } from "@/components/ReviewStatusBadge";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { hhmmss, speakerName } from "@/lib/format";

export type ClipRow = NonNullable<ReturnType<typeof useClips>["data"]>["items"][number];

/** Clips as a table: play one in place, or open it to review. */
export function ClipTable({
  items,
  showRecording = true,
}: {
  items: ClipRow[];
  showRecording?: boolean;
}) {
  return (
    <Table>
      <TableHeader>
        <TableRow className="bg-muted/40 hover:bg-muted/40">
          <TableHead className="w-12 pl-4">
            <span className="sr-only">Play</span>
          </TableHead>
          <TableHead>Clip</TableHead>
          {showRecording && <TableHead>Recording</TableHead>}
          <TableHead>At</TableHead>
          <TableHead className="text-right">Length</TableHead>
          <TableHead>Speaker</TableHead>
          <TableHead>Status</TableHead>
          <TableHead className="pr-4">Text</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {items.map((c) => {
          const text = c.verbatim_text ?? c.draft_text;
          return (
            <TableRow key={c.id} className="relative">
              <TableCell className="pl-4">
                <PlayButton src={clipAudioUrl(c.id, "wav")} label={`clip ${c.display_number}`} />
              </TableCell>
              <TableCell className="font-semibold">
                <span className="flex items-center gap-2">
                  <Link
                    className="rounded-sm text-primary after:absolute after:inset-0 after:content-[''] hover:underline focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
                    to={`/review/${c.id}?status=all`}
                  >
                    {c.display_number}
                  </Link>
                  <Button
                    size="icon"
                    variant="ghost"
                    className="relative z-10 size-8 shrink-0"
                    aria-label={`Copy audio URL for clip ${c.display_number}`}
                    title="Copy direct clip audio URL"
                    onClick={async (event) => {
                      event.stopPropagation();
                      try {
                        const link = await getClipAudioLink(c.id);
                        await navigator.clipboard.writeText(
                          new URL(link.url, window.location.origin).href,
                        );
                        toast.success("Clip audio URL copied", {
                          description: link.url.startsWith("https://storage.googleapis.com/")
                            ? "Permanent Cloud Storage audio URL. Public clips open directly in a browser."
                            : "Local audio URL. Recipients need access to this Studio server.",
                        });
                      } catch {
                        toast.error("Could not copy the link", {
                          description: "Could not fetch or copy the audio URL. Please try again.",
                        });
                      }
                    }}
                  >
                    <CopyIcon aria-hidden />
                  </Button>
                </span>
              </TableCell>
              {showRecording && (
                <TableCell className="text-muted-foreground">
                  <span className="block max-w-64 truncate" title={c.source_file}>
                    {c.source_file}
                  </span>
                </TableCell>
              )}
              <TableCell className="tabular-nums">{hhmmss(c.start_s)}</TableCell>
              <TableCell className="text-right tabular-nums">{c.duration_s.toFixed(1)} s</TableCell>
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
  );
}
