import type { ReactNode } from "react";

type Props = { title: string; id: string; children: ReactNode };

/** One titled block of the clip page. */
export function Section({ title, id, children }: Props) {
  return (
    <section
      aria-labelledby={id}
      className="space-y-3 rounded border border-neutral-200 bg-white p-4"
    >
      <h2 id={id} className="font-semibold">
        {title}
      </h2>
      {children}
    </section>
  );
}
