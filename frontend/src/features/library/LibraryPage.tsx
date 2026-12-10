import { FolderOpenIcon } from "lucide-react";

import { useSources } from "@/api/hooks";
import { EmptyState } from "@/components/EmptyState";
import { PageHeader } from "@/components/PageHeader";
import { QueryState } from "@/components/QueryState";
import { TableSkeleton } from "@/components/TableSkeleton";
import { Card } from "@/components/ui/card";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { hhmmss } from "@/lib/format";

/** The recordings the studio knows about. */
export function LibraryPage() {
  const { data, isPending, error } = useSources();
  return (
    <section aria-labelledby="lib-title" className="space-y-6">
      <PageHeader
        id="lib-title"
        title="Library"
        description="Source recordings. Clips are cut from these; the originals are never changed."
      />
      <Card className="py-0">
        <QueryState isPending={isPending} error={error} skeleton={<TableSkeleton rows={3} />}>
          {data?.length === 0 ? (
            <EmptyState icon={FolderOpenIcon} title="No recordings yet">
              Add one with <code>emotion-clips build path/to/recording.mp3</code>.
            </EmptyState>
          ) : (
            <Table>
              <TableHeader>
                <TableRow className="bg-muted/40 hover:bg-muted/40">
                  <TableHead className="w-12 pl-4">#</TableHead>
                  <TableHead>File</TableHead>
                  <TableHead>Length</TableHead>
                  <TableHead>Licence</TableHead>
                  <TableHead className="pr-4 text-right">Added</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {data?.map((s) => (
                  <TableRow key={s.id}>
                    <TableCell className="pl-4 text-muted-foreground tabular-nums">
                      {s.id}
                    </TableCell>
                    <TableCell className="font-medium">{s.file_name}</TableCell>
                    <TableCell className="tabular-nums">
                      {s.duration_s == null ? "?" : hhmmss(s.duration_s)}
                    </TableCell>
                    <TableCell className="text-muted-foreground">{s.licence_note}</TableCell>
                    <TableCell className="pr-4 text-right text-muted-foreground">
                      {new Date(s.added_at).toLocaleDateString()}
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
