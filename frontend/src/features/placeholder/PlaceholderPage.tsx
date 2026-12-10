import { ConstructionIcon } from "lucide-react";

import { EmptyState } from "@/components/EmptyState";
import { PageHeader } from "@/components/PageHeader";
import { Card } from "@/components/ui/card";

type Props = { title: string; milestone: string };

/** Pages planned in the architecture doc that are not built yet. */
export function PlaceholderPage({ title, milestone }: Props) {
  return (
    <section className="space-y-6">
      <PageHeader title={title} />
      <Card>
        <EmptyState icon={ConstructionIcon} title="Coming soon">
          This page arrives in {milestone}.
        </EmptyState>
      </Card>
    </section>
  );
}
