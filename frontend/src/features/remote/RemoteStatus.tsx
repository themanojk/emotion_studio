import {
  CheckCircle2Icon,
  CircleIcon,
  Clock3Icon,
  LoaderCircleIcon,
  XCircleIcon,
} from "lucide-react";
import { cn } from "@/lib/utils";

export function RemoteStatus({ status, label }: { status: string; label: string }) {
  const running = ["running", "cleaning_up"].includes(status);
  const waiting = [
    "queued",
    "launching",
    "reconciling",
    "cancelling",
    "batched",
    "preparing",
    "launch_requested",
    "evaluation_requested",
    "evaluation_launch_requested",
  ].includes(status);
  const complete = status === "completed";
  const failed = status === "failed";
  const Icon = running
    ? LoaderCircleIcon
    : waiting
      ? Clock3Icon
      : complete
        ? CheckCircle2Icon
        : failed
          ? XCircleIcon
          : CircleIcon;
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs font-medium",
        running || complete
          ? "border-success/30 bg-success/10 text-success"
          : waiting
            ? "border-warning/30 bg-warning/10 text-warning"
            : failed
              ? "border-destructive/30 bg-destructive/10 text-destructive"
              : "border-border bg-muted text-muted-foreground",
      )}
    >
      <Icon
        aria-hidden
        className={cn("size-3.5 shrink-0", running && "motion-safe:animate-spin")}
      />
      {label}
    </span>
  );
}
