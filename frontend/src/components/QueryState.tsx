import { CircleAlertIcon } from "lucide-react";
import type { ReactNode } from "react";

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Skeleton } from "@/components/ui/skeleton";

type Props = {
  isPending: boolean;
  error: Error | null;
  children: ReactNode;
  /** What to show while loading; a few grey lines by default. */
  skeleton?: ReactNode;
};

/** Loading and error states shared by every page that reads from the API. */
export function QueryState({ isPending, error, children, skeleton }: Props) {
  if (isPending)
    return (
      <div role="status" aria-label="Loading" className="space-y-3">
        {skeleton ?? (
          <>
            <Skeleton className="h-8 w-1/3" />
            <Skeleton className="h-24 w-full" />
            <Skeleton className="h-24 w-full" />
          </>
        )}
      </div>
    );
  if (error)
    return (
      <Alert variant="destructive">
        <CircleAlertIcon aria-hidden />
        <AlertTitle>Could not load</AlertTitle>
        <AlertDescription>{error.message}. Is the API running (make api)?</AlertDescription>
      </Alert>
    );
  return <>{children}</>;
}
