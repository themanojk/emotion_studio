import { PageHeader } from "@/components/PageHeader";
import { TrainingPanel } from "./TrainingPanel";

export function TrainingPage() {
  return (
    <section className="space-y-6" aria-labelledby="training-title">
      <PageHeader
        id="training-title"
        title="Training"
        description="Select reviewed recordings, train one shared model across speakers, and compare saved checkpoints locally or in the cloud."
      />
      <TrainingPanel />
    </section>
  );
}
