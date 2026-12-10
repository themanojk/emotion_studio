import type { MomentDecision } from "@/api/hooks";
import { Badge } from "@/components/ui/badge";

type Props = { decision: MomentDecision | "needs_review"; decidedBy?: "auto" | "human" | null };

/** The answer for a moment, in words (colour is never the only signal). */
export function DecisionBadge({ decision, decidedBy }: Props) {
  if (decision === "accepted")
    return decidedBy === "auto" ? (
      <Badge title="Accepted by its detector score: clear laughter">Yes (auto)</Badge>
    ) : (
      <Badge>Yes</Badge>
    );
  if (decision === "rejected") return <Badge variant="secondary">No</Badge>;
  return <Badge variant="outline">Optional</Badge>;
}
