import { useState } from "react";
import { toast } from "sonner";

import { useRenameSpeaker, type SpeakerSummary } from "@/api/hooks";
import { Input } from "@/components/ui/input";

type Props = { speaker: SpeakerSummary };

/** The speaker's name, edited in place: Enter or leaving the field saves, Escape undoes. */
export function SpeakerName({ speaker }: Props) {
  const rename = useRenameSpeaker();
  const saved = speaker.name ?? "";
  const [name, setName] = useState(saved);
  const [base, setBase] = useState(saved);
  if (base !== saved) {
    // the name changed elsewhere (a merge, another tab): show it
    setBase(saved);
    setName(saved);
  }

  function save() {
    if (name.trim() === saved) return;
    rename.mutate(
      { id: speaker.id, name },
      {
        onSuccess: (r) =>
          toast.success(r.name ? `${speaker.key} is now ${r.name}` : `${speaker.key} has no name`),
        onError: (e) => {
          toast.error(`Not renamed: ${e.message}`);
          setName(saved);
        },
      },
    );
  }

  return (
    <Input
      value={name}
      placeholder="Add a name"
      aria-label={`Name of ${speaker.key}`}
      className="h-8 w-48"
      disabled={rename.isPending}
      onChange={(e) => setName(e.target.value)}
      onBlur={save}
      onKeyDown={(e) => {
        if (e.key === "Enter") e.currentTarget.blur();
        if (e.key === "Escape") setName(saved);
      }}
    />
  );
}
