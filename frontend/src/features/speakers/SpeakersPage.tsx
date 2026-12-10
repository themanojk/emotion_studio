import { UsersIcon } from "lucide-react";
import { Link } from "react-router";

import { clipAudioUrl } from "@/api/client";
import { useSpeakers } from "@/api/hooks";
import { EmptyState } from "@/components/EmptyState";
import { PageHeader } from "@/components/PageHeader";
import { PlayButton } from "@/components/PlayButton";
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
  stickyEnd,
} from "@/components/ui/table";
import { minutes, speakerName } from "@/lib/format";

import { CreateSpeaker } from "./CreateSpeaker";
import { MergeControl } from "./MergeControl";
import { SpeakerName } from "./SpeakerName";

/** Every voice the matcher found: hear it, name it, merge two ids of one person, open its clips. */
export function SpeakersPage() {
  const { data, isPending, error } = useSpeakers();
  return (
    <section aria-labelledby="speakers-title" className="space-y-6">
      <PageHeader
        id="speakers-title"
        title="Speakers"
        actions={<CreateSpeaker />}
        description="Each voice gets an id (spk_001) and is matched across recordings. Play a sample, give it a name, and if one person got two ids, merge them. Names are for you; the dataset keeps the id."
      />
      <Card className="gap-0 py-0">
        <QueryState isPending={isPending} error={error} skeleton={<TableSkeleton />}>
          {data?.length === 0 ? (
            <EmptyState icon={UsersIcon} title="No speakers yet">
              Create a speaker now, add one during upload, or build clips to discover voices.
            </EmptyState>
          ) : (
            <Table>
              <TableHeader>
                <TableRow className="bg-muted/40 hover:bg-muted/40">
                  <TableHead className="w-12 pl-4">
                    <span className="sr-only">Sample</span>
                  </TableHead>
                  <TableHead>Name</TableHead>
                  <TableHead>Id</TableHead>
                  <TableHead>Recordings</TableHead>
                  <TableHead className="text-right">Clips</TableHead>
                  <TableHead className="text-right">Approved</TableHead>
                  <TableHead className="text-right">Training-ready</TableHead>
                  <TableHead className="text-right">Approved audio</TableHead>
                  <TableHead className={`pr-4 ${stickyEnd}`}>Merge</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {data?.map((sp) => (
                  <TableRow key={sp.id}>
                    <TableCell className="pl-4">
                      {sp.sample_clip_id != null && (
                        <PlayButton
                          src={clipAudioUrl(sp.sample_clip_id, "wav")}
                          label={`a sample of ${speakerName(sp)}`}
                        />
                      )}
                    </TableCell>
                    <TableCell>
                      <SpeakerName speaker={sp} />
                    </TableCell>
                    <TableCell className="font-mono text-xs text-muted-foreground">
                      <span className="block max-w-28 truncate" title={sp.key}>
                        {sp.key}
                      </span>
                    </TableCell>
                    <TableCell
                      className="max-w-56 truncate text-muted-foreground"
                      title={sp.recordings.join(", ")}
                    >
                      {sp.recordings.join(", ")}
                    </TableCell>
                    <TableCell className="text-right tabular-nums">
                      <Link className="text-primary hover:underline" to={`/clips?speaker=${sp.id}`}>
                        {sp.clips}
                      </Link>
                    </TableCell>
                    <TableCell className="text-right tabular-nums">{sp.approved}</TableCell>
                    <TableCell className="text-right tabular-nums">{sp.eligible}</TableCell>
                    <TableCell className="text-right tabular-nums">
                      {minutes(sp.seconds / 60)}
                    </TableCell>
                    <TableCell className={`pr-4 ${stickyEnd}`}>
                      <MergeControl speaker={sp} others={data.filter((o) => o.id !== sp.id)} />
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
