import type { ReactNode } from "react";

type Props = {
  isPending: boolean;
  error: Error | null;
  children: ReactNode;
};

/** Loading and error states shared by every page that reads from the API. */
export function QueryState({ isPending, error, children }: Props) {
  if (isPending) return <p className="text-neutral-500">Loading…</p>;
  if (error)
    return (
      <p role="alert" className="text-red-700">
        Could not load: {error.message}. Is the API running (make api)?
      </p>
    );
  return <>{children}</>;
}
