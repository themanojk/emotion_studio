import { useStats } from "../../api/hooks";
import { QueryState } from "../../components/QueryState";
import { duration, labelName } from "../../lib/format";

/** Dataset numbers counted the way the collection rules ask: raw, candidate, approved and
 * unreviewed time separately; per label, the union of reviewed intervals (never double counted). */
export function DashboardPage() {
  const { data, isPending, error } = useStats();
  return (
    <section aria-labelledby="dash-title" className="space-y-6">
      <h1 id="dash-title" className="text-2xl font-semibold">
        Dataset
      </h1>
      <QueryState isPending={isPending} error={error}>
        {data && (
          <>
            <dl className="grid grid-cols-2 gap-4 sm:grid-cols-5">
              <Stat label="Raw recordings" value={duration(data.raw_source_hours)} />
              <Stat label="Candidate clips" value={duration(data.candidate_hours)} />
              <Stat label="Approved" value={duration(data.approved_hours)} />
              <Stat label="Unreviewed" value={duration(data.unreviewed_hours)} />
              <Stat label="Training eligible" value={duration(data.training_eligible_hours)} />
            </dl>
            <p className="text-sm text-neutral-600">
              {data.sources} recordings · {data.clips} clips (
              {Object.entries(data.clips_by_review_status)
                .map(([status, n]) => `${n} ${status.replaceAll("_", " ")}`)
                .join(", ") || "none yet"}
              ). Unreviewed speech is unknown, not neutral.
            </p>
            <table className="w-full border-collapse bg-white text-sm">
              <caption className="sr-only">Reviewed time per delivery label</caption>
              <thead>
                <tr className="border-b text-left">
                  <th className="p-2">Delivery label</th>
                  <th className="p-2 text-right">Reviewed</th>
                  <th className="p-2 text-right">Approved</th>
                </tr>
              </thead>
              <tbody>
                {Object.entries(data.labels).map(([label, v]) => (
                  <tr key={label} className="border-b">
                    <td className="p-2">{labelName(label)}</td>
                    <td className="p-2 text-right">{duration(v.reviewed_hours)}</td>
                    <td className="p-2 text-right">{duration(v.approved_hours)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {Object.keys(data.by_speaker).length > 0 && (
              <table className="w-full border-collapse bg-white text-sm">
                <caption className="p-2 text-left font-medium">Reviewed time per speaker</caption>
                <thead>
                  <tr className="border-b text-left">
                    <th className="p-2">Speaker</th>
                    <th className="p-2">Label</th>
                    <th className="p-2 text-right">Time</th>
                  </tr>
                </thead>
                <tbody>
                  {Object.entries(data.by_speaker).flatMap(([speaker, labels]) =>
                    Object.entries(labels).map(([label, hours]) => (
                      <tr key={`${speaker}-${label}`} className="border-b">
                        <td className="p-2">{speaker}</td>
                        <td className="p-2">{labelName(label)}</td>
                        <td className="p-2 text-right">{duration(hours)}</td>
                      </tr>
                    )),
                  )}
                </tbody>
              </table>
            )}
          </>
        )}
      </QueryState>
    </section>
  );
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded border border-neutral-200 bg-white p-4">
      <dt className="text-xs uppercase tracking-wide text-neutral-500">{label}</dt>
      <dd className="mt-1 text-2xl font-semibold">{value}</dd>
    </div>
  );
}
