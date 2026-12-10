import { useState } from "react";

import { useClipEdit, type ClipDetail } from "../../api/hooks";
import { SaveStatus } from "./SaveStatus";
import { Section } from "./Section";

type Props = { clip: ClipDetail; onReload: () => void };
type RightsStatus = ClipDetail["record"]["rights"]["status"];

/** Permission to use this audio: status, where the evidence is, the permitted use and expiry. */
export function RightsSection({ clip, onReload }: Props) {
  const r = clip.record.rights;
  const [status, setStatus] = useState<RightsStatus>(r.status);
  const [evidence, setEvidence] = useState(r.evidence_ref ?? "");
  const [scope, setScope] = useState(r.permitted_scope ?? "");
  const [expiry, setExpiry] = useState(r.expiry ?? "");
  const save = useClipEdit("rights", clip.id);
  const input = "mt-1 block w-full rounded border border-neutral-300 px-2 py-1";

  return (
    <Section title="Rights" id="rights-title">
      <div className="grid gap-3 text-sm sm:grid-cols-2">
        <label>
          Status
          <select
            className={input}
            value={status}
            onChange={(e) => setStatus(e.target.value as RightsStatus)}
          >
            <option value="pending">Pending</option>
            <option value="approved">Approved</option>
            <option value="rejected">Rejected</option>
          </select>
        </label>
        <label>
          Evidence reference (permission record ID, never a private path)
          <input className={input} value={evidence} onChange={(e) => setEvidence(e.target.value)} />
        </label>
        <label>
          Permitted use / scope
          <input className={input} value={scope} onChange={(e) => setScope(e.target.value)} />
        </label>
        <label>
          Expiry
          <input
            type="date"
            className={input}
            value={expiry}
            onChange={(e) => setExpiry(e.target.value)}
          />
        </label>
      </div>
      <div className="flex items-center gap-3">
        <button
          type="button"
          className="rounded bg-neutral-900 px-3 py-1.5 text-sm text-white disabled:opacity-50"
          disabled={save.isPending}
          onClick={() =>
            save.mutate({
              revision: clip.record.review.revision,
              status,
              evidence_ref: evidence.trim() || null,
              permitted_scope: scope.trim() || null,
              expiry: expiry || null,
            })
          }
        >
          Save rights
        </button>
        <SaveStatus error={save.error} isSuccess={save.isSuccess} onReload={onReload} />
      </div>
    </Section>
  );
}
