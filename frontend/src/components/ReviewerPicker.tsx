import { useUsers } from "../api/hooks";
import { setReviewer } from "../lib/reviewer";
import { useReviewer } from "../lib/useReviewer";

/** "Reviewing as": who review changes are recorded under, until there is a login. */
export function ReviewerPicker() {
  const { data: users } = useUsers();
  const handle = useReviewer();
  const owner = users?.find((u) => u.role === "owner");
  return (
    <label className="ml-auto flex items-center gap-2 text-sm">
      <span className="text-neutral-600">Reviewing as</span>
      <select
        className="rounded border border-neutral-300 bg-white px-2 py-1"
        value={handle ?? ""}
        onChange={(e) => setReviewer(e.target.value || null)}
      >
        <option value="">
          {owner ? `${owner.name} (owner, default)` : "Tenant owner (default)"}
        </option>
        {users
          ?.filter((u) => u.handle)
          .map((u) => (
            <option key={u.id} value={u.handle ?? ""}>
              {u.name} · {u.role}
            </option>
          ))}
      </select>
    </label>
  );
}
