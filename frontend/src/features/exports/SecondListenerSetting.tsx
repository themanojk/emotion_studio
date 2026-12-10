import { toast } from "sonner";

import { useProjectSettings, useSetProjectSettings } from "@/api/hooks";
import { Checkbox } from "@/components/ui/checkbox";
import { Label } from "@/components/ui/label";

/** The project's one review rule people choose: whether laughing clips need a second listener. */
export function SecondListenerSetting() {
  const { data } = useProjectSettings();
  const save = useSetProjectSettings();
  if (!data) return null;
  const on = data.require_second_listener;
  return (
    <div className="flex items-start gap-3 rounded-lg border p-3 text-sm">
      <Checkbox
        id="second-listener"
        className="mt-0.5"
        checked={on}
        disabled={save.isPending}
        onCheckedChange={(v) =>
          save.mutate(
            { require_second_listener: v === true },
            {
              onSuccess: (r) =>
                toast.success(
                  `${r.require_second_listener ? "Second listener required" : "Your approval is enough"}: ` +
                    `${r.clips_changed} clip${r.clips_changed === 1 ? "" : "s"} changed`,
                ),
              onError: (e) => toast.error(`Not changed: ${e.message}`),
            },
          )
        }
      />
      <div className="space-y-1">
        <Label htmlFor="second-listener" className="font-medium">
          Laughing clips need a second listener
        </Label>
        <p className="text-muted-foreground">
          {on
            ? "As the collection rules ask: a different person confirms each laughing clip before it is training-ready."
            : "Off: your approval alone makes a clip training-ready. Exports say the second listener was waived, and no record claims one."}
        </p>
      </div>
    </div>
  );
}
