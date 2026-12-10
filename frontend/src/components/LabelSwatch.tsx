import { labelColour, tint } from "@/lib/labels";
import { cn } from "@/lib/utils";

type Props = { label?: string | null; colour?: string; hatched?: boolean; className?: string };

/** A small colour chip for a delivery label (decorative: the label's name is always beside it). */
export function LabelSwatch({ label, colour, hatched = false, className }: Props) {
  const c = colour ?? labelColour(label);
  return (
    <span
      aria-hidden
      className={cn("inline-block h-3 w-3 shrink-0 rounded-[3px] border", className)}
      style={{
        borderColor: c,
        background: hatched
          ? `repeating-linear-gradient(135deg, ${tint(c, 70)} 0 3px, ${tint(c, 15)} 3px 6px)`
          : tint(c, 55),
      }}
    />
  );
}
