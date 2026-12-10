import { HistoryIcon } from "lucide-react";

import type { ClipDetail } from "@/api/hooks";

import { Section } from "./Section";

type Props = { revisions: ClipDetail["revisions"] };

/** Earlier revisions of the clip: what changed, by whom, when. */
export function HistoryCard({ revisions }: Props) {
  return (
    <Section
      title="History"
      id="history-title"
      description={`${revisions.length} earlier revision${revisions.length === 1 ? "" : "s"}`}
    >
      <ol className="relative space-y-3 border-l pl-4">
        {revisions.map((r) => (
          <li key={r.revision} className="text-sm">
            <HistoryIcon
              aria-hidden
              className="absolute -left-2 size-4 rounded-full bg-card text-muted-foreground"
            />
            <span className="font-medium">revision {r.revision}</span> → {r.note ?? "change"}
            <span className="block text-xs text-muted-foreground">
              by {r.changed_by ?? "?"}, {new Date(r.created_at).toLocaleString()}
            </span>
          </li>
        ))}
      </ol>
    </Section>
  );
}
