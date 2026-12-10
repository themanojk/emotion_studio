import { Loader2Icon } from "lucide-react";
import type { ComponentProps } from "react";

import { Button } from "@/components/ui/button";

type Props = ComponentProps<typeof Button> & { saving: boolean };

/** A primary button that shows a spinner and stays disabled while its save runs. */
export function SaveButton({ saving, disabled, children, ...rest }: Props) {
  return (
    <Button disabled={saving || disabled} aria-busy={saving} {...rest}>
      {saving && <Loader2Icon aria-hidden className="animate-spin" />}
      {children}
    </Button>
  );
}
