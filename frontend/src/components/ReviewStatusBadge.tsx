import { Badge } from "@/components/ui/badge";
import { labelName } from "@/lib/format";
import { cn } from "@/lib/utils";

type Props = { status: string };

// the same colours everywhere a review status is shown; the text carries the meaning
const STYLES: Record<string, string> = {
  draft: "bg-secondary text-secondary-foreground",
  needs_correction: "bg-warning/15 text-amber-800 dark:text-amber-300",
  approved: "bg-success/15 text-emerald-800 dark:text-emerald-300",
  rejected: "bg-destructive/10 text-destructive dark:bg-destructive/20",
};
const DOTS: Record<string, string> = {
  draft: "bg-muted-foreground",
  needs_correction: "bg-warning",
  approved: "bg-success",
  rejected: "bg-destructive",
};

/** A clip's review status. */
export function ReviewStatusBadge({ status }: Props) {
  return (
    <Badge className={cn("gap-1.5", STYLES[status] ?? STYLES.draft)}>
      <span aria-hidden className={cn("size-1.5 rounded-full", DOTS[status] ?? DOTS.draft)} />
      {labelName(status)}
    </Badge>
  );
}
