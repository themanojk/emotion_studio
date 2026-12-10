import { ShieldCheckIcon } from "lucide-react";
import { toast } from "sonner";

import { useSourceRights, type Source } from "@/api/hooks";
import { SaveButton } from "@/components/SaveButton";
import { Badge } from "@/components/ui/badge";

type Props = { source: Source };

/** A recording's rights, and one click to approve them for all its clips. */
export function RightsCell({ source }: Props) {
  const save = useSourceRights();
  if (source.rights_status === "approved") return <Badge>Approved</Badge>;
  if (source.rights_status === "rejected") return <Badge variant="destructive">Rejected</Badge>;
  return (
    <SaveButton
      size="sm"
      variant="outline"
      saving={save.isPending}
      onClick={() =>
        save.mutate(
          { id: source.id, status: "approved" },
          {
            onSuccess: (r) =>
              toast.success(
                `Rights approved for ${source.file_name} (${r.clips_changed} clip${r.clips_changed === 1 ? "" : "s"})`,
              ),
            onError: (e) => toast.error(`Not saved: ${e.message}`),
          },
        )
      }
      title="You confirm this recording may be used for TTS training; applies to all its clips"
    >
      <ShieldCheckIcon aria-hidden /> Approve rights
    </SaveButton>
  );
}
