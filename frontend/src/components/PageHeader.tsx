import type { ReactNode } from "react";

type Props = {
  id?: string;
  title: ReactNode;
  description?: ReactNode;
  /** Shown before the title, e.g. a status badge row. */
  meta?: ReactNode;
  actions?: ReactNode;
};

/** The title block at the top of every page: title, a muted description, and actions. */
export function PageHeader({ id, title, description, meta, actions }: Props) {
  return (
    <div className="flex flex-wrap items-end justify-between gap-4">
      <div className="min-w-0 space-y-1">
        <div className="flex flex-wrap items-center gap-2">
          <h1 id={id} className="text-2xl font-semibold tracking-tight">
            {title}
          </h1>
          {meta}
        </div>
        {description && <p className="max-w-3xl text-sm text-muted-foreground">{description}</p>}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </div>
  );
}
