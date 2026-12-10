import { toast } from "sonner";

import { useProjectSettings, useSetProjectSettings } from "@/api/hooks";
import { Checkbox } from "@/components/ui/checkbox";
import { Label } from "@/components/ui/label";

function plural(n: number, word: string) {
  return `${n} ${word}${n === 1 ? "" : "s"}`;
}

/** Whether built clips are approved by the machine, without anyone listening. Exports mark every
 * such clip as approved by "auto", so nobody mistakes it for a person's review. */
export function AutoApproveSetting() {
  const { data } = useProjectSettings();
  const save = useSetProjectSettings();
  if (!data) return null;
  const on = data.auto_approve;
  const spot = data.spot_checks ?? {};
  return (
    <div className="flex items-start gap-3 rounded-lg border p-3 text-sm">
      <Checkbox
        id="auto-approve"
        className="mt-0.5"
        checked={on}
        disabled={save.isPending}
        onCheckedChange={(v) =>
          save.mutate(
            { auto_approve: v === true },
            {
              onSuccess: (r) => {
                if (!r.auto_approve) return toast.success("Automatic approval off");
                const left = Object.entries(r.clips_left ?? {})
                  .map(([why, n]) => `${n}: ${why}`)
                  .join("; ");
                toast.success(
                  `Automatic approval on: ${plural(r.clips_approved ?? 0, "clip")} approved` +
                    (left ? `. Left for you: ${left}` : ""),
                );
              },
              onError: (e) => toast.error(`Not changed: ${e.message}`),
            },
          )
        }
      />
      <div className="space-y-1">
        <Label htmlFor="auto-approve" className="font-medium">
          Approve new clips automatically
        </Label>
        <p className="text-muted-foreground">
          {on
            ? 'On: every built clip is approved with the laughter, text and speaker the machine found, as reviewer "auto". Exports say nobody listened to those. Clips you reviewed stay yours.'
            : "Off: a person approves each clip (Review → Listen through)."}
        </p>
        {(spot.waiting ?? 0) + (spot.confirmed ?? 0) + (spot.rejected ?? 0) > 0 && (
          <p>
            Spot check (a random 10% of machine approvals, for a person): {spot.waiting ?? 0}{" "}
            waiting, {spot.confirmed ?? 0} confirmed, {spot.rejected ?? 0} rejected.
          </p>
        )}
      </div>
    </div>
  );
}
