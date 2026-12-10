import { CircleCheckBigIcon, CircleIcon } from "lucide-react";

import type { ClipDetail } from "@/api/hooks";
import { Badge } from "@/components/ui/badge";

import { Section } from "./Section";

type Props = { problems: ClipDetail["eligibility_problems"] };

/** What still blocks this clip from training, as a checklist of open gates. */
export function EligibilityCard({ problems }: Props) {
  const open = problems.length;
  return (
    <Section
      title="Training eligibility"
      id="eligibility-title"
      actions={
        open === 0 ? (
          <Badge className="bg-success/15 text-emerald-800 dark:text-emerald-300">Eligible</Badge>
        ) : (
          <Badge className="bg-warning/15 text-amber-800 dark:text-amber-300">
            {open} gate{open === 1 ? "" : "s"} open
          </Badge>
        )
      }
    >
      {open === 0 ? (
        <p className="flex items-center gap-2 text-sm">
          <CircleCheckBigIcon aria-hidden className="size-4 text-success" />
          Training eligible: every gate passes.
        </p>
      ) : (
        <ul className="grid gap-1.5 text-sm" aria-label="Open gates">
          {problems.map((p) => (
            <li key={p} className="flex items-start gap-2">
              <CircleIcon aria-hidden className="mt-0.5 size-3.5 shrink-0 text-muted-foreground" />
              <span>{p}</span>
            </li>
          ))}
        </ul>
      )}
    </Section>
  );
}
