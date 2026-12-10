import type { Run } from "@/api/hooks";

const part = (step: string, word: string) => {
  const m = new RegExp(`${word} (\\d+)/(\\d+)`).exec(step);
  return m ? { i: Number(m[1]), n: Math.max(1, Number(m[2])) } : null;
};

/** A build only names its steps; turn them into a rough share of the work and plain words.
 * Stages, by their usual share of a build: finding the laugh 5%, who speaks 5-60%, matching
 * voices to 65%, transcribing and cutting each clip 65-99%. */
export function runProgress(run: Run): { pct: number | null; text: string | null } {
  const step = run.step ?? "";
  if (run.pct != null) return { pct: run.pct, text: step || null };
  if (run.kind !== "build") return { pct: null, text: step || null };
  const d = part(step, "diarization part");
  if (d)
    return {
      pct: 5 + Math.round((55 * d.i) / d.n),
      text: `Finding who speaks: part ${d.i} of ${d.n}`,
    };
  if (step.startsWith("diarization skipped"))
    return { pct: 60, text: "One speaker: no need to separate voices" };
  if (step.startsWith("voices"))
    return { pct: 62, text: `Matching voices: ${step.slice(6).replace(/[()]/g, "").trim()}` };
  const c = part(step, "clip");
  if (c)
    return {
      pct: 65 + Math.round((34 * c.i) / c.n),
      text: `Transcribing and cutting clip ${c.i} of ${c.n}${step.includes(" at ") ? ` (${step.split(" at ")[1]})` : ""}`,
    };
  if (step.startsWith("laughter")) return { pct: 3, text: "Finding the laughs" };
  return { pct: null, text: step || null };
}
