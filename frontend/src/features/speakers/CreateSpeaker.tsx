import { UserPlusIcon } from "lucide-react";
import { Dialog } from "radix-ui";
import { useState } from "react";
import { toast } from "sonner";

import { useCreateSpeaker } from "@/api/hooks";
import { SaveButton } from "@/components/SaveButton";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

export function CreateSpeaker() {
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const [error, setError] = useState<string | null>(null);
  const create = useCreateSpeaker();

  async function submit() {
    if (!name.trim() || create.isPending) return;
    setError(null);
    try {
      const speaker = await create.mutateAsync({ name: name.trim() });
      toast.success(`${speaker.name ?? name.trim()} added`);
      setOpen(false);
      setName("");
    } catch (e) {
      setError((e as Error).message);
    }
  }

  return (
    <Dialog.Root
      open={open}
      onOpenChange={(value) => {
        if (!create.isPending) {
          setOpen(value);
          setError(null);
        }
      }}
    >
      <Dialog.Trigger asChild>
        <Button>
          <UserPlusIcon aria-hidden /> Create speaker
        </Button>
      </Dialog.Trigger>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-50 bg-black/50" />
        <Dialog.Content className="fixed left-1/2 top-1/2 z-50 w-[calc(100%-2rem)] max-w-md -translate-x-1/2 -translate-y-1/2 rounded-xl border bg-background p-6 shadow-lg">
          <Dialog.Title className="text-lg font-semibold">Create speaker</Dialog.Title>
          <Dialog.Description className="mb-4 text-sm text-muted-foreground">
            Add a name now, then select this speaker when uploading recordings.
          </Dialog.Description>
          <form
            className="space-y-4"
            onSubmit={(event) => {
              event.preventDefault();
              void submit();
            }}
          >
            <div className="space-y-2">
              <Label htmlFor="create-speaker-name">Speaker name</Label>
              <Input
                id="create-speaker-name"
                value={name}
                onChange={(event) => setName(event.target.value)}
                maxLength={200}
                required
                disabled={create.isPending}
              />
            </div>
            {error && (
              <p role="alert" className="text-sm text-destructive">
                {error}
              </p>
            )}
            <div className="flex justify-end gap-2">
              <Dialog.Close asChild>
                <Button type="button" variant="outline" disabled={create.isPending}>
                  Cancel
                </Button>
              </Dialog.Close>
              <SaveButton type="submit" saving={create.isPending} disabled={!name.trim()}>
                Save speaker
              </SaveButton>
            </div>
          </form>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
