import type { Moment } from "@/api/hooks";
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
import { cn } from "@/lib/utils";

import { DecisionBadge } from "./DecisionBadge";

type Props = { moments: Moment[]; currentId: number | null; onPick: (id: number) => void };

/** Every moment, strongest first: click one to listen to it. */
export function MomentList({ moments, currentId, onPick }: Props) {
  return (
    <Card className="py-0">
      <Table aria-label="Moments, strongest first">
        <TableHeader>
          <TableRow className="bg-muted/40 hover:bg-muted/40">
            <TableHead className="pl-4">At</TableHead>
            <TableHead>Score</TableHead>
            <TableHead title="Suggested from the analysis; not reviewed">Who</TableHead>
            <TableHead>Answer</TableHead>
            <TableHead className="pr-4">Clip</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {moments.map((m) => (
            <TableRow
              key={m.id}
              aria-current={m.id === currentId ? "true" : undefined}
              className={cn("cursor-pointer", m.id === currentId && "bg-accent")}
              onClick={() => onPick(m.id)}
            >
              <TableCell className="pl-4">
                <button
                  type="button"
                  className="font-mono tabular-nums underline-offset-2 hover:underline"
                  onClick={(e) => {
                    e.stopPropagation();
                    onPick(m.id);
                  }}
                >
                  {hhmmss(m.at_s)}
                </button>
              </TableCell>
              <TableCell className="tabular-nums text-muted-foreground">
                {m.score.toFixed(3)}
              </TableCell>
              <TableCell
                className="text-muted-foreground"
                title={
                  m.voice_confidence != null
                    ? `Suggested: ${Math.round(m.voice_confidence * 100)}% sure${m.voice_ambiguous ? ", another voice is about as likely" : ""}`
                    : undefined
                }
              >
                {m.voice != null ? `Voice ${m.voice}${m.voice_ambiguous ? "?" : ""}` : "—"}
              </TableCell>
              <TableCell>
                <DecisionBadge decision={m.decision} decidedBy={m.decided_by} />
              </TableCell>
              <TableCell className="pr-4 text-muted-foreground">
                {m.clips.map((c) => c.display_number).join(", ") || "—"}
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </Card>
  );
}
