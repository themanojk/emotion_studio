import type { MomentDecision } from "@/api/hooks";
import { Badge } from "@/components/ui/badge";

type Props = { decision: MomentDecision | "needs_review" };

/** The answer for a moment, in words (colour is never the only signal). */
export function DecisionBadge({ decision }: Props) {
  if (decision === "accepted") return <Badge>Yes</Badge>;
  if (decision === "rejected") return <Badge variant="secondary">No</Badge>;
  return <Badge variant="outline">Not answered</Badge>;
}
