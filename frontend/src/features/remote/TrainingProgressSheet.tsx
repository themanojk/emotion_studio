import { type TrainingJob } from "@/api/hooks";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";
import { TrainingRunCard } from "./TrainingRunCard";

/** Live progress in the same right-hand drawer used by recording job history. */
export function TrainingProgressSheet({
  jobId,
  job,
  error,
  onClose,
}: {
  jobId: string | null;
  job?: TrainingJob;
  error?: string;
  onClose: () => void;
}) {
  return (
    <Sheet open={jobId !== null} onOpenChange={(open) => !open && onClose()}>
      <SheetContent className="w-full overflow-y-auto sm:max-w-xl">
        <SheetHeader>
          <SheetTitle>Training progress</SheetTitle>
          <SheetDescription>
            {job?.speaker_name ?? "Preparing training status"}. Updates refresh automatically.
            Closing this panel leaves the job running.
          </SheetDescription>
        </SheetHeader>
        <div className="space-y-4 px-4 pb-6">
          {error && <p role="alert">{error}</p>}
          {job ? <TrainingRunCard job={job} /> : <p role="status">Loading training status…</p>}
        </div>
      </SheetContent>
    </Sheet>
  );
}
