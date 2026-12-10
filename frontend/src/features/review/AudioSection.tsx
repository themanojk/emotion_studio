import { PauseIcon, PlayIcon, SkipBackIcon, Trash2Icon } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { clipAudioUrl } from "@/api/client";
import { useClipEdit, type ClipDetail } from "@/api/hooks";
import { LabelSwatch } from "@/components/LabelSwatch";
import { SaveButton } from "@/components/SaveButton";
import { Segmented } from "@/components/Segmented";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Kbd } from "@/components/ui/kbd";
import { NativeSelect, NativeSelectOption } from "@/components/ui/native-select";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { SUGGESTION_COLOUR } from "@/lib/labels";
import { cn } from "@/lib/utils";

import { isTyping } from "@/lib/isTyping";
import { SaveStatus } from "./SaveStatus";
import { Section } from "./Section";
import {
  covered,
  findOverlap,
  fromRecord,
  initialSpans,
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
  /** The spans as they stand on screen, saved or not (for "Approve as heard"). */
  onDraft?: (spans: DraftSpan[]) => void;
};

const MIN_SPAN_S = 0.05;

/** Listen, see the machine's suggestions, and draw the reviewed delivery spans. */
export function AudioSection({ clip, onPlayer, onReload, onDraft }: Props) {
  const rec = clip.record;
  const duration = rec.audio.duration_seconds;
  const [kind, setKind] = useState<"wav" | "archive">("wav");
  const [saved, setSaved] = useState(() => fromRecord(rec));
  const [start] = useState(() => initialSpans(rec));
  const [spans, setSpans] = useState<DraftSpan[]>(start.spans);
  useEffect(() => onDraft?.(spans), [spans, onDraft]);
  const [selected, setSelected] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [redraw, setRedraw] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [now, setNow] = useState(0);
  const player = useRef<PlayerControls | null>(null);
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
  const labelled = covered(spans);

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
    <Section
      title="Audio and delivery spans"
      id="audio-title"
      description="Drag across the waveform to draw a span; label it with keys 1–4."
      actions={
        <Segmented
          label="Audio file"
          value={kind}
          onChange={setKind}
          options={[
            { value: "wav", label: "24 kHz WAV" },
            {
              value: "archive",
              label: `Original ${(rec.audio.archive?.sample_rate_hz ?? 0) / 1000 || "?"} kHz · ${rec.audio.archive?.channels ?? "?"} ch`,
            },
          ]}
        />
      }
    >
      <div className="flex flex-wrap items-center gap-2">
        <Tooltip>
          <TooltipTrigger asChild>
            <Button
              size="icon"
              className="rounded-full"
              aria-label={playing ? "Pause" : "Play"}
              aria-keyshortcuts="Space"
              onClick={() => player.current?.playPause()}
            >
              {playing ? <PauseIcon aria-hidden /> : <PlayIcon aria-hidden />}
            </Button>
          </TooltipTrigger>
          <TooltipContent>
            Play / pause <Kbd>Space</Kbd>
          </TooltipContent>
        </Tooltip>
        <Tooltip>
          <TooltipTrigger asChild>
            <Button
              size="icon"
              variant="ghost"
              aria-label="Back to the start"
              onClick={() => player.current?.seek(0)}
            >
              <SkipBackIcon aria-hidden />
            </Button>
          </TooltipTrigger>
          <TooltipContent>Back to the start</TooltipContent>
        </Tooltip>
        <span className="font-mono text-sm tabular-nums text-muted-foreground">
          {now.toFixed(2)} / {duration.toFixed(2)} s
        </span>
        <span className="ml-auto text-xs text-muted-foreground" aria-live="polite">
          <strong className="font-medium text-foreground">{time(labelled)}</strong> of{" "}
          {time(duration)} labelled. Time without a span is{" "}
          <strong className="font-medium text-foreground">unknown</strong>, not neutral.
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
        onReady={(c) => {
          player.current = c;
          onPlayer(c);
        }}
        onTime={setNow}
        onPlaying={setPlaying}
      />
      <ul
        className="flex flex-wrap items-center gap-x-4 gap-y-2 text-xs text-muted-foreground"
        aria-label="Legend"
      >
        <li className="flex items-center gap-1.5">
          <LabelSwatch colour={SUGGESTION_COLOUR} hatched />
          Laughter suggestion (PANNs, a proposal, not a label)
        </li>
        {LABELS.map((l) => (
          <li key={l.label} className="flex items-center gap-1.5">
            <Kbd>{l.key}</Kbd>
            <LabelSwatch colour={l.colour} />
            {l.name}
          </li>
        ))}
        <li className="flex items-center gap-1.5">
          <Kbd>Del</Kbd> removes the selected span
        </li>
      </ul>
      {start.fromSuggestion && !sameSpans(spans, saved) && saved.length === 0 && (
        <p className="rounded-lg bg-accent px-3 py-2 text-xs text-accent-foreground">
          Pre-filled from the laughter suggestion, with the label guessed from the words inside it.
          Listen, then adjust the edges or the label if needed; nothing is saved until you approve
          or click Save spans.
        </p>
      )}
      {message && (
        <Alert variant="destructive">
          <AlertDescription>{message}</AlertDescription>
        </Alert>
      )}
      {spans.length === 0 ? (
        <div className="flex flex-col items-center gap-2 rounded-lg border border-dashed px-4 py-5 text-center text-sm text-muted-foreground">
          <p>No reviewed spans yet. Drag across the waveform to draw one.</p>
          <p>
            No laughter or smiling in this clip? Mark it as plain speech; neutral speech is useful
            data too. Reject it in Decision only if the audio itself is unusable.
          </p>
          <Button
            variant="outline"
            size="sm"
            onClick={() =>
              apply([
                { key: newKey(), label: "neutral", start_s: 0, end_s: duration, intensity: null },
              ])
            }
          >
            Mark the whole clip neutral
          </Button>
        </div>
      ) : (
        <div className="rounded-lg border">
          <Table>
            <TableHeader>
              <TableRow className="bg-muted/40 hover:bg-muted/40">
                <TableHead className="pl-3">Span</TableHead>
                <TableHead>Label</TableHead>
                <TableHead>Intensity</TableHead>
                <TableHead className="pr-3">
                  <span className="sr-only">Actions</span>
                </TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {sorted(spans).map((s) => (
                <TableRow
                  key={s.key}
                  data-state={s.key === selected ? "selected" : undefined}
                  aria-selected={s.key === selected}
                >
                  <TableCell className="pl-3">
                    <button
                      type="button"
                      className="flex items-center gap-2 rounded-sm font-mono text-xs tabular-nums hover:underline"
                      onClick={() => setSelected(s.key)}
                    >
                      <LabelSwatch label={s.label} />
                      {round3(s.start_s).toFixed(2)}–{round3(s.end_s).toFixed(2)} s
                    </button>
                  </TableCell>
                  <TableCell>
                    <span className="flex items-center gap-2">
                      <NativeSelect
                        size="sm"
                        aria-label={`Label for span at ${s.start_s.toFixed(2)} s`}
                        aria-invalid={!s.label}
                        value={s.label ?? ""}
                        onChange={(e) => setLabel(s.key, e.target.value as Label)}
                      >
                        <NativeSelectOption value="" disabled>
                          Pick a label
                        </NativeSelectOption>
                        {LABELS.map((l) => (
                          <NativeSelectOption key={l.label} value={l.label}>
                            {l.key} {l.name}
                          </NativeSelectOption>
                        ))}
                      </NativeSelect>
                      {!s.label && (
                        <Badge variant="destructive" className="font-normal">
                          needs a label
                        </Badge>
                      )}
                    </span>
                  </TableCell>
                  <TableCell>
                    <NativeSelect
                      size="sm"
                      aria-label={`Intensity for span at ${s.start_s.toFixed(2)} s`}
                      value={s.intensity ?? ""}
                      onChange={(e) =>
                        setIntensity(s.key, (e.target.value || null) as Intensity | null)
                      }
                    >
                      <NativeSelectOption value="">Not rated</NativeSelectOption>
                      {INTENSITIES.map((i) => (
                        <NativeSelectOption key={i} value={i}>
                          {i}
                        </NativeSelectOption>
                      ))}
                    </NativeSelect>
                  </TableCell>
                  <TableCell className="pr-3 text-right">
                    <Button
                      variant="ghost"
                      size="icon-sm"
                      className="text-muted-foreground hover:text-destructive"
                      onClick={() => remove(s.key)}
                      aria-label={`Delete ${labelInfo(s.label)?.name ?? "unlabelled"} span at ${s.start_s.toFixed(2)} s`}
                    >
                      <Trash2Icon aria-hidden />
                    </Button>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      )}
      <div className="flex flex-wrap items-center gap-3">
        <SaveButton saving={save.isPending} onClick={submit} disabled={!dirty}>
          Save spans
        </SaveButton>
        {dirty && (
          <span
            className={cn("flex items-center gap-1.5 text-sm text-amber-700 dark:text-amber-300")}
          >
            <span aria-hidden className="size-1.5 rounded-full bg-warning" /> Unsaved changes
          </span>
        )}
        <SaveStatus
          what="Spans"
          error={save.error}
          isSuccess={save.isSuccess && !dirty}
          submittedAt={save.submittedAt}
          onReload={onReload}
        />
      </div>
    </Section>
  );
}
