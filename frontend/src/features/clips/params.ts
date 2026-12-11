import type { ClipFilter, DeliveryFilter, QueueStatus } from "@/api/hooks";

export const DELIVERY_OPTIONS: { value: DeliveryFilter; label: string }[] = [
  { value: "expressive", label: "Any expressive label" },
  { value: "speaker_smiling", label: "Smiling speech" },
  { value: "speaker_laughing_words", label: "Laughing while speaking" },
  { value: "standalone_laughter", label: "Standalone laughter" },
  { value: "neutral", label: "Contains neutral speech" },
  { value: "unlabeled", label: "No delivery labels" },
];

const STATUSES: QueueStatus[] = [
  "draft",
  "needs_correction",
  "approved",
  "rejected",
  "second_listen",
  "spot_check",
];

const num = (v: string | null) => (v && /^\d+$/.test(v) ? Number(v) : undefined);

/** The Clips page filter lives in the URL (?status=&speaker=&recording=&ready=&q=). Without a
 * status it shows every clip, unlike the review queue. */
export function clipsFilter(p: URLSearchParams): ClipFilter {
  const ready = p.get("ready");
  const f: ClipFilter = {
    delivery: DELIVERY_OPTIONS.find((o) => o.value === p.get("delivery"))?.value,
    status: STATUSES.find((s) => s === p.get("status")),
    speaker_id: num(p.get("speaker")),
    source_id: num(p.get("recording")),
    eligible: ready === "yes" ? true : ready === "no" ? false : undefined,
    text: p.get("q")?.trim() || undefined,
  };
  return Object.fromEntries(Object.entries(f).filter(([, v]) => v !== undefined)) as ClipFilter;
}

export function clipsParams(f: ClipFilter): URLSearchParams {
  const p = new URLSearchParams();
  if (f.delivery) p.set("delivery", f.delivery);
  if (f.status) p.set("status", f.status);
  if (f.speaker_id !== undefined) p.set("speaker", String(f.speaker_id));
  if (f.source_id !== undefined) p.set("recording", String(f.source_id));
  if (f.eligible !== undefined) p.set("ready", f.eligible ? "yes" : "no");
  if (f.text) p.set("q", f.text);
  return p;
}
