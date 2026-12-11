import { Link } from "react-router";

import { useClips } from "@/api/hooks";
import { Card } from "@/components/ui/card";
import { ClipTable } from "@/features/clips/ClipTable";

/** The clips cut from this recording (by a build or a split), on its own page. */
export function RecordingClips({ sourceId }: { sourceId: number }) {
  const { data } = useClips({ source_id: sourceId });
  if (!data || data.total === 0) return null;
  return (
    <Card className="gap-0 overflow-hidden py-0" aria-label="Clips from this recording">
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1 border-b px-4 py-3">
        <h2 className="font-semibold">Clips from this recording</h2>
        <span className="text-sm text-muted-foreground">
          {data.total}
          {data.total > data.items.length && ` (the first ${data.items.length} shown)`}
        </span>
        <Link
          to={`/clips?recording=${sourceId}`}
          className="ml-auto text-sm text-primary underline"
        >
          Filter them in Clips
        </Link>
      </div>
      <div className="max-h-[32rem] overflow-auto">
        <ClipTable items={data.items} showRecording={false} />
      </div>
    </Card>
  );
}
