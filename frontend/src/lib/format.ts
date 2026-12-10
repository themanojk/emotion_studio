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

/** Hours as the API reports them -> "1.5 h" from one hour up, else "12.3 min". */
export function duration(hours: number): string {
  return hours >= 1 ? `${hours.toFixed(2)} h` : minutes(hours * 60);
}

/** speaker_laughing_words -> "Speaker laughing words" */
export function labelName(label: string): string {
  const text = label.replaceAll("_", " ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** A speaker as people know them: the name someone gave, else the machine id (spk_001). */
export function speakerName(sp: { key: string; name?: string | null }): string {
  return sp.name || sp.key;
}
