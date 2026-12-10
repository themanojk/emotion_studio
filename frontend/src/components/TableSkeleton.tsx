import { Skeleton } from "@/components/ui/skeleton";

type Props = { rows?: number };

/** Placeholder rows while a table loads. */
export function TableSkeleton({ rows = 5 }: Props) {
  return (
    <div className="space-y-2 p-4">
      <Skeleton className="h-8 w-full" />
      {Array.from({ length: rows }, (_, i) => (
        <Skeleton key={i} className="h-10 w-full opacity-70" />
      ))}
    </div>
  );
}
