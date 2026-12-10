import { CircleCheckBigIcon, CircleIcon } from "lucide-react";

import type { ClipDetail } from "@/api/hooks";
import { Badge } from "@/components/ui/badge";

import { Section } from "./Section";

type Props = { problems: ClipDetail["eligibility_problems"] };

// which card on the page clears each gate
function sectionFor(problem: string): { id: string; name: string } {
  const p = problem.toLowerCase();
  if (p.includes("rights")) return { id: "rights-title", name: "Rights" };
  if (p.includes("speaker not")) return { id: "speaker-title", name: "Speaker" };
  if (p.includes("verbatim") || p.includes("language"))
    return { id: "transcript-title", name: "Transcript" };
  if (p.includes("delivery span")) return { id: "audio-title", name: "Audio" };
  if (p.includes("quality") || p.includes("ownership") || p.includes("channel"))
    return { id: "quality-title", name: "Quality" };
  return { id: "decision-title", name: "Decision" };
}

function goTo(id: string) {
  const el = document.getElementById(id);
  el?.scrollIntoView({ behavior: "smooth", block: "start" });
  el?.closest<HTMLElement>("[role=region]")?.focus({ preventScroll: true });
}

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
      {open > 0 && (
        <p className="text-xs text-muted-foreground">
          Each line is a step still to do. Click one to go to the card that clears it; save that
          card and the line disappears.
        </p>
      )}
      {open === 0 ? (
        <p className="flex items-center gap-2 text-sm">
          <CircleCheckBigIcon aria-hidden className="size-4 text-success" />
          Training eligible: every gate passes.
        </p>
      ) : (
        <ul className="grid gap-1.5 text-sm" aria-label="Open gates">
          {problems.map((p) => {
            const section = sectionFor(p);
            return (
              <li key={p}>
                <button
                  type="button"
                  onClick={() => goTo(section.id)}
                  className="group flex w-full items-start gap-2 rounded-md px-1 py-0.5 text-left hover:bg-accent focus-visible:ring-3 focus-visible:ring-ring/50 focus-visible:outline-none"
                >
                  <CircleIcon
                    aria-hidden
                    className="mt-0.5 size-3.5 shrink-0 text-muted-foreground"
                  />
                  <span className="flex-1">{p}</span>
                  <span className="text-xs text-muted-foreground opacity-0 group-hover:opacity-100 group-focus-visible:opacity-100">
                    {section.name} →
                  </span>
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </Section>
  );
}
