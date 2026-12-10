import type { Moment } from "@/api/hooks";

/** Strongest first: the likeliest laughs are answered first, so a listener can stop early. */
export function byStrength(moments: Moment[]): Moment[] {
  return [...moments].sort((a, b) => b.score - a.score || a.at_s - b.at_s);
}

/** The next moment still without an answer after `current` (in list order), wrapping around. */
export function nextPending(list: Moment[], currentId: number | null): Moment | null {
  const start = Math.max(0, list.findIndex((m) => m.id === currentId) + 1);
  for (let i = 0; i < list.length; i++) {
    const m = list[(start + i) % list.length];
    if (m && m.decision === "pending" && m.id !== currentId) return m;
  }
  return null;
}
