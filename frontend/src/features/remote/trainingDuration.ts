/** Display eligible audio duration without rounding short clips to zero hours. */
export function trainingDuration(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return "Unavailable";
  const tenths = Math.round(seconds * 10);
  const hours = Math.floor(tenths / 36000);
  const minutes = Math.floor((tenths % 36000) / 600);
  const remainder = (tenths % 600) / 10;
  return [hours ? `${hours} hr` : "", minutes ? `${minutes} min` : "", `${remainder} sec`]
    .filter(Boolean)
    .join(" ");
}
