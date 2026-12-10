import type { ReactNode } from "react";

import {
  Card,
  CardAction,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { cn } from "@/lib/utils";

type Props = {
  title: string;
  id: string;
  description?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
  className?: string;
};

/** One titled card of the clip page (a labelled region, so it can be found by its title). */
export function Section({ title, id, description, actions, children, className }: Props) {
  return (
    <Card
      role="region"
      aria-labelledby={id}
      tabIndex={-1}
      className={cn("gap-4 outline-none", className)}
    >
      <CardHeader className="border-b">
        <CardTitle>
          <h2 id={id} className="scroll-mt-24 text-sm font-semibold">
            {title}
          </h2>
        </CardTitle>
        {description && <CardDescription className="text-xs">{description}</CardDescription>}
        {actions && <CardAction>{actions}</CardAction>}
      </CardHeader>
      <CardContent className="space-y-4">{children}</CardContent>
    </Card>
  );
}
