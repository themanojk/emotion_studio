import type { ReactNode } from "react";

import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { cn } from "@/lib/utils";

type Option<T extends string> = { value: T; label: ReactNode; className?: string };

type Props<T extends string> = {
  label: string;
  /** null: nothing chosen yet. */
  value: T | null;
  options: Option<T>[];
  onChange: (value: T) => void;
  size?: "sm" | "default";
  className?: string;
};

/** One choice out of a few, as a joined row of buttons (a radio group to assistive tech). */
export function Segmented<T extends string>({
  label,
  value,
  options,
  onChange,
  size = "sm",
  className,
}: Props<T>) {
  return (
    <ToggleGroup
      type="single"
      variant="outline"
      size={size}
      spacing={0}
      aria-label={label}
      value={value ?? ""}
      // a click on the chosen option would clear it; a choice is always required here
      onValueChange={(v) => v && onChange(v as T)}
      className={cn("bg-background", className)}
    >
      {options.map((o) => (
        <ToggleGroupItem
          key={o.value}
          value={o.value}
          className={cn(
            "gap-1.5 data-[state=on]:bg-primary data-[state=on]:text-primary-foreground",
            o.className,
          )}
        >
          {o.label}
        </ToggleGroupItem>
      ))}
    </ToggleGroup>
  );
}
