/** 3725 -> "1:02:05" */
export function hhmmss(seconds: number): string {
  const t = Math.floor(seconds);
  const h = Math.floor(t / 3600);
  const m = Math.floor((t % 3600) / 60);
  const s = t % 60;
  return `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

export function minutes(value: number): string {
  return `${value.toFixed(1)} min`;
}
