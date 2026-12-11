import { FolderOpenIcon, RadarIcon } from "lucide-react";
import { Link } from "react-router";

import { sourcePreviewUrl } from "@/api/client";
import { useSources } from "@/api/hooks";
import { EmptyState } from "@/components/EmptyState";
import { PageHeader } from "@/components/PageHeader";
import { QueryState } from "@/components/QueryState";
import { TableSkeleton } from "@/components/TableSkeleton";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
  stickyEnd,
} from "@/components/ui/table";
import { hhmmss } from "@/lib/format";

import { ProcessingCell } from "./ProcessingCell";
import { SourceSpeakers } from "./SourceSpeakers";
import { RightsCell } from "./RightsCell";
import { UploadButton } from "./UploadButton";
import { YouTubeImport } from "./YouTubeImport";

/** The recordings the studio knows about. */
export function LibraryPage() {
  const { data, isPending, error } = useSources();
  return (
    <section aria-labelledby="lib-title" className="space-y-6">
      <PageHeader
        id="lib-title"
        title="Library"
        description="Source recordings. Upload a recording, then choose Find laughs when you want to process it. Listen to the candidates, answer Yes or No, and build clips from the Yes answers. The originals are never changed."
        actions={<UploadButton />}
      />
      <YouTubeImport />
      <Card className="py-0">
        <QueryState isPending={isPending} error={error} skeleton={<TableSkeleton rows={3} />}>
          {data?.length === 0 ? (
            <EmptyState icon={FolderOpenIcon} title="No recordings yet">
              Upload a recording (wav, mp3, m4a, flac…) with the button above.
            </EmptyState>
          ) : (
            <Table>
              <TableHeader>
                <TableRow className="bg-muted/40 hover:bg-muted/40">
                  <TableHead className="w-12 pl-4">#</TableHead>
                  <TableHead>File</TableHead>
                  <TableHead>Length</TableHead>
                  <TableHead>Processing</TableHead>
                  <TableHead>Preview (30 sec)</TableHead>
                  <TableHead>Speakers</TableHead>
                  <TableHead>Rights</TableHead>
                  <TableHead>Added</TableHead>
                  <TableHead className={`pr-4 text-right ${stickyEnd}`}>
                    <span className="sr-only">Actions</span>
                  </TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {data?.map((s) => (
                  <TableRow key={s.id}>
                    <TableCell className="pl-4 text-muted-foreground tabular-nums">
                      {s.id}
                    </TableCell>
                    <TableCell className="font-medium">
                      <Link
                        to={`/library/${s.id}`}
                        title={s.file_name}
                        className="block max-w-80 truncate hover:underline"
                      >
                        {s.file_name}
                      </Link>
                    </TableCell>
                    <TableCell className="tabular-nums">
                      {s.duration_s == null ? "?" : hhmmss(s.duration_s)}
                    </TableCell>
                    <TableCell className="min-w-52 whitespace-normal">
                      <ProcessingCell progress={s.progress} />
                    </TableCell>
                    <TableCell>
                      <audio
                        controls
                        preload="none"
                        src={sourcePreviewUrl(s.id)}
                        aria-label={`Preview ${s.file_name}`}
                        className="h-9 w-56"
                      >
                        <track kind="captions" />
                      </audio>
                    </TableCell>
                    <TableCell>
                      <SourceSpeakers source={s} />
                    </TableCell>
                    <TableCell>
                      <RightsCell source={s} />
                    </TableCell>
                    <TableCell className="text-muted-foreground">
                      {new Date(s.added_at).toLocaleDateString()}
                    </TableCell>
                    <TableCell className={`pr-4 text-right ${stickyEnd}`}>
                      {!s.progress || s.progress.state === "new" ? (
                        <Button asChild size="sm">
                          <Link to={`/library/${s.id}`}>
                            <RadarIcon aria-hidden /> Find laughs
                          </Link>
                        </Button>
                      ) : (
                        <Button asChild size="sm" variant="outline">
                          <Link to={`/library/${s.id}`}>
                            <FolderOpenIcon aria-hidden /> Open
                          </Link>
                        </Button>
                      )}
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
