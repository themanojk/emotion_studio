import { labelName } from "../../lib/format";

const COLOURS: Record<string, string> = {
  draft: "bg-neutral-100 text-neutral-800 border-neutral-300",
  needs_correction: "bg-amber-50 text-amber-900 border-amber-300",
  approved: "bg-emerald-50 text-emerald-900 border-emerald-300",
  rejected: "bg-red-50 text-red-900 border-red-300",
};

type Props = { status: string };

/** Review status as text in a coloured outline (the text carries the meaning, not the colour). */
export function StatusBadge({ status }: Props) {
  return (
    <span
      className={`inline-block rounded border px-1.5 py-0.5 text-xs ${COLOURS[status] ?? COLOURS.draft}`}
    >
      {labelName(status)}
    </span>
  );
}
