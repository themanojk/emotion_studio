import { useStats } from "../../api/hooks";
import { QueryState } from "../../components/QueryState";
import { minutes } from "../../lib/format";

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
            <dl className="grid grid-cols-2 gap-4 sm:grid-cols-4">
              <Stat label="Recordings" value={String(data.sources)} />
              <Stat label="Recorded audio" value={minutes(data.source_minutes)} />
              <Stat label="Kept clips" value={String(data.clips)} />
              <Stat label="Clip audio" value={minutes(data.clip_minutes)} />
            </dl>
            <table className="w-full border-collapse bg-white text-sm">
              <caption className="sr-only">Kept clips per emotion and speaker</caption>
              <thead>
                <tr className="border-b text-left">
                  <th className="p-2">Emotion</th>
                  <th className="p-2">Speaker</th>
                  <th className="p-2 text-right">Clips</th>
                  <th className="p-2 text-right">Minutes</th>
                </tr>
              </thead>
              <tbody>
                {Object.entries(data.by_emotion).flatMap(([emotion, e]) =>
                  Object.entries(e.speakers).map(([speaker, v]) => (
                    <tr key={`${emotion}-${speaker}`} className="border-b">
                      <td className="p-2">{emotion}</td>
                      <td className="p-2">{speaker}</td>
                      <td className="p-2 text-right">{v.clips}</td>
                      <td className="p-2 text-right">{v.minutes.toFixed(1)}</td>
                    </tr>
                  )),
                )}
                {Object.keys(data.by_emotion).length === 0 && (
                  <tr>
                    <td colSpan={4} className="p-4 text-neutral-500">
                      No clips yet. Add recordings and run a build.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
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
