import { useSources } from "../../api/hooks";
import { QueryState } from "../../components/QueryState";
import { hhmmss } from "../../lib/format";

export function LibraryPage() {
  const { data, isPending, error } = useSources();
  return (
    <section aria-labelledby="lib-title" className="space-y-4">
      <h1 id="lib-title" className="text-2xl font-semibold">
        Library
      </h1>
      <QueryState isPending={isPending} error={error}>
        <table className="w-full border-collapse bg-white text-sm">
          <thead>
            <tr className="border-b text-left">
              <th className="p-2">#</th>
              <th className="p-2">File</th>
              <th className="p-2">Length</th>
              <th className="p-2">Licence</th>
              <th className="p-2">Added</th>
            </tr>
          </thead>
          <tbody>
            {data?.map((s) => (
              <tr key={s.id} className="border-b">
                <td className="p-2">{s.id}</td>
                <td className="p-2">{s.file_name}</td>
                <td className="p-2">{s.duration_s == null ? "?" : hhmmss(s.duration_s)}</td>
                <td className="p-2">{s.licence_note}</td>
                <td className="p-2">{new Date(s.added_at).toLocaleDateString()}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </QueryState>
    </section>
  );
}
