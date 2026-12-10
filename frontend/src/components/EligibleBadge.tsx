import { BadgeCheckIcon } from "lucide-react";

import { Badge } from "@/components/ui/badge";

/** Marks a clip that passes every training gate. */
export function EligibleBadge() {
  return (
    <Badge variant="outline" className="border-success/50 text-emerald-700 dark:text-emerald-300">
      <BadgeCheckIcon aria-hidden />
      Eligible
    </Badge>
  );
}
