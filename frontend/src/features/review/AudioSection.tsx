import { useEffect, useState } from "react";

import { clipAudioUrl } from "../../api/client";
import { useClipEdit, type ClipDetail } from "../../api/hooks";
import { isTyping } from "./isTyping";
import { SaveStatus } from "./SaveStatus";
import { Section } from "./Section";
import {
  covered,
  findOverlap,
  fromRecord,
  INTENSITIES,
  type Intensity,
  type Label,
  labelInfo,
  LABELS,
  newKey,
  round3,
  sameSpans,
  sorted,
  toBody,
  type DraftSpan,
} from "./spans";
import { Waveform, type PlayerControls } from "./Waveform";

type Props = {
  clip: ClipDetail;
  onPlayer: (controls: PlayerControls | null) => void;
  onReload: () => void;
};

const MIN_SPAN_S = 0.05;

/** Listen, see the machine's suggestions, and draw the reviewed delivery spans. */
export function AudioSection({ clip, onPlayer, onReload }: Props) {
  const rec = clip.record;
  const duration = rec.audio.duration_seconds;
  const [kind, setKind] = useState<"wav" | "archive">("wav");
  const [saved, setSaved] = useState(() => fromRecord(rec));
  const [spans, setSpans] = useState<DraftSpan[]>(saved);
  const [selected, setSelected] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [redraw, setRedraw] = useState(0);
  const save = useClipEdit("spans", clip.id);

  function refuse(text: string) {
    setMessage(text);
    setRedraw((n) => n + 1); // put the region back where it was
  }

  function apply(next: DraftSpan[]): boolean {
    const clash = findOverlap(next);
    if (clash) {
      refuse(
        `Spans cannot overlap (${clash[0].start_s.toFixed(2)}–${clash[0].end_s.toFixed(2)} s and ` +
          `${clash[1].start_s.toFixed(2)}–${clash[1].end_s.toFixed(2)} s). Shorten one first.`,
      );
      return false;
    }
    setMessage(null);
    setSpans(next);
    return true;
  }

  function create(start: number, end: number) {
    if (end - start < MIN_SPAN_S) return;
    const span: DraftSpan = {
      key: newKey(),
      label: null,
      start_s: Math.max(0, start),
      end_s: Math.min(duration, end),
      intensity: null,
    };
    if (apply([...spans, span])) setSelected(span.key);
  }

  function change(key: string, start: number, end: number) {
    apply(spans.map((s) => (s.key === key ? { ...s, start_s: start, end_s: end } : s)));
  }

  function setLabel(key: string, label: Label) {
    setSpans((all) => all.map((s) => (s.key === key ? { ...s, label } : s)));
  }

  function setIntensity(key: string, intensity: Intensity | null) {
    setSpans((all) => all.map((s) => (s.key === key ? { ...s, intensity } : s)));
  }

  function remove(key: string) {
    setSpans((all) => all.filter((s) => s.key !== key));
    if (selected === key) setSelected(null);
  }

  // 1-4 label the selected span; Delete removes it
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (!selected || isTyping(e.target) || e.metaKey || e.ctrlKey || e.altKey) return;
      const info = LABELS.find((l) => l.key === e.key);
      if (info) {
        e.preventDefault();
        setSpans((all) => all.map((s) => (s.key === selected ? { ...s, label: info.label } : s)));
      } else if (e.key === "Delete" || e.key === "Backspace") {
        e.preventDefault();
        setSpans((all) => all.filter((s) => s.key !== selected));
        setSelected(null);
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [selected]);

  const unlabelled = spans.filter((s) => !s.label).length;
  const dirty = !sameSpans(spans, saved);

  function submit() {
    if (unlabelled) {
      setMessage("Pick a label for every span before saving.");
      return;
    }
    save.mutate(
      { revision: rec.review.revision, spans: toBody(spans) },
      { onSuccess: (c) => setSaved(fromRecord(c.record)) },
    );
  }

  const time = (x: number) => `${x.toFixed(2)} s`;

  return (
    <Section title="Audio and delivery spans" id="audio-title">
      <div className="flex flex-wrap items-center gap-4 text-sm">
        <fieldset className="flex items-center gap-3">
          <legend className="sr-only">Audio file</legend>
          <label className="flex items-center gap-1">
            <input
              type="radio"
              name="audio-kind"
              checked={kind === "wav"}
              onChange={() => setKind("wav")}
            />
            24 kHz mono WAV (what training uses)
          </label>
          <label className="flex items-center gap-1">
            <input
              type="radio"
              name="audio-kind"
              checked={kind === "archive"}
              onChange={() => setKind("archive")}
            />
            Original ({rec.audio.archive?.sample_rate_hz ?? "?"} Hz,{" "}
            {rec.audio.archive?.channels ?? "?"} ch)
          </label>
        </fieldset>
        <span className="text-neutral-600">
          Space plays or pauses. Drag across the waveform to draw a span; keys 1–4 label the
          selected span, Delete removes it.
        </span>
      </div>
      <Waveform
        url={clipAudioUrl(clip.id, kind)}
        suggestions={rec.delivery.machine_suggestions}
        spans={spans}
        selected={selected}
        redraw={redraw}
        onCreate={create}
        onChange={change}
        onSelect={setSelected}
        onReady={onPlayer}
      />
      <ul className="flex flex-wrap gap-3 text-xs" aria-label="Legend">
        <li className="flex items-center gap-1">
          <span aria-hidden className="inline-block h-3 w-5 border border-amber-500 bg-amber-200" />
          Laughter suggestion (PANNs, a proposal, not a label)
        </li>
        {LABELS.map((l) => (
          <li key={l.label} className="flex items-center gap-1">
            <span
              aria-hidden
              className="inline-block h-3 w-5 border border-neutral-400"
              style={{ background: l.colour }}
            />
            {l.key} {l.name}
          </li>
        ))}
      </ul>
      <p className="text-sm text-neutral-700">
        {time(covered(spans))} of {time(duration)} labelled. Time without a span is{" "}
        <strong>unknown</strong>, not neutral.
      </p>
      {message && (
        <p role="alert" className="text-sm text-red-700">
          {message}
        </p>
      )}
      {spans.length === 0 ? (
        <p className="text-sm text-neutral-600">No reviewed spans yet.</p>
      ) : (
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b text-left">
              <th className="p-1">Span</th>
              <th className="p-1">Label</th>
              <th className="p-1">Intensity</th>
              <th className="p-1">
                <span className="sr-only">Actions</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {sorted(spans).map((s) => (
              <tr
                key={s.key}
                className={`border-b ${s.key === selected ? "bg-neutral-100" : ""}`}
                aria-selected={s.key === selected}
              >
                <td className="p-1 tabular-nums">
                  <button type="button" className="underline" onClick={() => setSelected(s.key)}>
                    {round3(s.start_s).toFixed(2)}–{round3(s.end_s).toFixed(2)} s
                  </button>
                </td>
                <td className="p-1">
                  <select
                    aria-label={`Label for span at ${s.start_s.toFixed(2)} s`}
                    className="rounded border border-neutral-300 px-1"
                    value={s.label ?? ""}
                    onChange={(e) => setLabel(s.key, e.target.value as Label)}
                  >
                    <option value="" disabled>
                      Pick a label
                    </option>
                    {LABELS.map((l) => (
                      <option key={l.label} value={l.label}>
                        {l.key} {l.name}
                      </option>
                    ))}
                  </select>
                  {!s.label && <span className="ml-2 text-red-700">needs a label</span>}
                </td>
                <td className="p-1">
                  <select
                    aria-label={`Intensity for span at ${s.start_s.toFixed(2)} s`}
                    className="rounded border border-neutral-300 px-1"
                    value={s.intensity ?? ""}
                    onChange={(e) =>
                      setIntensity(s.key, (e.target.value || null) as Intensity | null)
                    }
                  >
                    <option value="">Not rated</option>
                    {INTENSITIES.map((i) => (
                      <option key={i} value={i}>
                        {i}
                      </option>
                    ))}
                  </select>
                </td>
                <td className="p-1 text-right">
                  <button
                    type="button"
                    className="text-red-700 underline"
                    onClick={() => remove(s.key)}
                    aria-label={`Delete ${labelInfo(s.label)?.name ?? "unlabelled"} span at ${s.start_s.toFixed(2)} s`}
                  >
                    Delete
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <div className="flex items-center gap-3">
        <button
          type="button"
          className="rounded bg-neutral-900 px-3 py-1.5 text-sm text-white disabled:opacity-50"
          onClick={submit}
          disabled={save.isPending || !dirty}
        >
          Save spans
        </button>
        {dirty && <span className="text-sm text-amber-800">Unsaved changes</span>}
        <SaveStatus error={save.error} isSuccess={save.isSuccess && !dirty} onReload={onReload} />
      </div>
    </Section>
  );
}
