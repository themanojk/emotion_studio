import { useUsers } from "@/api/hooks";
import { Avatar, AvatarFallback } from "@/components/ui/avatar";
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectLabel,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { setReviewer } from "@/lib/reviewer";
import { useReviewer } from "@/lib/useReviewer";

const OWNER = "__owner__";

function initials(name: string): string {
  return name
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((w) => w[0]?.toUpperCase())
    .join("");
}

/** "Reviewing as": who review changes are recorded under, until there is a login. */
export function ReviewerPicker() {
  const { data: users } = useUsers();
  const handle = useReviewer();
  const owner = users?.find((u) => u.role === "owner");
  const current = users?.find((u) => u.handle === handle) ?? owner;

  return (
    <Select value={handle ?? OWNER} onValueChange={(v) => setReviewer(v === OWNER ? null : v)}>
      <SelectTrigger aria-label="Reviewing as" className="h-9 min-w-48 gap-2" size="default">
        <Avatar className="size-6">
          <AvatarFallback className="bg-primary/15 text-[10px] font-semibold text-primary">
            {current ? initials(current.name) : "?"}
          </AvatarFallback>
        </Avatar>
        <span className="sr-only sm:not-sr-only sm:text-xs sm:text-muted-foreground">
          Reviewing as
        </span>
        <SelectValue />
      </SelectTrigger>
      <SelectContent align="end">
        <SelectGroup>
          <SelectLabel>Changes are recorded under</SelectLabel>
          <SelectItem value={OWNER}>
            {owner ? `${owner.name} (owner, default)` : "Tenant owner (default)"}
          </SelectItem>
          {users
            ?.filter((u) => u.handle)
            .map((u) => (
              <SelectItem key={u.id} value={u.handle ?? ""}>
                {u.name} · {u.role}
              </SelectItem>
            ))}
        </SelectGroup>
      </SelectContent>
    </Select>
  );
}
