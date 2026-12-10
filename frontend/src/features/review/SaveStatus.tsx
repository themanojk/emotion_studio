import { CheckIcon, CircleAlertIcon, RefreshCwIcon } from "lucide-react";
import { useEffect } from "react";
import { toast } from "sonner";

import { ApiError } from "@/api/hooks";
import { Alert, AlertAction, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";

type Props = {
  /** What was saved, for the toast: "Quality checks". */
  what: string;
  error: Error | null;
  isSuccess: boolean;
  /** Changes on every save attempt, so the same outcome twice still shows a toast. */
  submittedAt: number;
  onReload: () => void;
};

/** What happened to the last save: a toast, and for a conflict (409) a way to reload. */
export function SaveStatus({ what, error, isSuccess, submittedAt, onReload }: Props) {
  const conflict = error instanceof ApiError && error.status === 409;
  useEffect(() => {
    if (!submittedAt) return;
    if (isSuccess) toast.success(`${what} saved`);
    else if (error && !conflict) toast.error(`${what} not saved`, { description: error.message });
  }, [submittedAt, isSuccess, error, conflict, what]);

  if (conflict)
    return (
      <Alert variant="destructive" className="basis-full">
        <CircleAlertIcon aria-hidden />
        <AlertTitle>This clip changed elsewhere</AlertTitle>
        <AlertDescription>
          Someone saved it since you opened it. Reload to see the latest version, then apply your
          change again.
        </AlertDescription>
        <AlertAction>
          <Button variant="outline" size="sm" onClick={onReload}>
            <RefreshCwIcon aria-hidden /> Reload
          </Button>
        </AlertAction>
      </Alert>
    );
  if (error)
    return (
      <p role="alert" className="flex items-center gap-1.5 text-sm text-destructive">
        <CircleAlertIcon aria-hidden className="size-4" /> Not saved: {error.message}
      </p>
    );
  if (isSuccess)
    return (
      <p role="status" className="flex items-center gap-1 text-sm text-muted-foreground">
        <CheckIcon aria-hidden className="size-4 text-success" /> Saved
      </p>
    );
  return null;
}
