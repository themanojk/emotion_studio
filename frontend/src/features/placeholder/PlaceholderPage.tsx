type Props = { title: string; milestone: string };

/** Pages planned in the architecture doc that are not built yet. */
export function PlaceholderPage({ title, milestone }: Props) {
  return (
    <section className="space-y-2">
      <h1 className="text-2xl font-semibold">{title}</h1>
      <p className="text-neutral-500">Arrives in {milestone}.</p>
    </section>
  );
}
