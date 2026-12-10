import { useEffect, useRef } from "react";
import WaveSurfer from "wavesurfer.js";
import RegionsPlugin, { type Region } from "wavesurfer.js/dist/plugins/regions.esm.js";

import type { ClipRecord } from "../../api/hooks";
import { labelInfo, UNLABELLED_COLOUR, type DraftSpan } from "./spans";

export type PlayerControls = {
  playPause: () => void;
  seek: (seconds: number) => void;
};

type Props = {
  url: string;
  suggestions: ClipRecord["delivery"]["machine_suggestions"];
  spans: DraftSpan[];
  selected: string | null;
  /** Bumped by the parent to redraw regions after it refused a change. */
  redraw: number;
  onCreate: (start: number, end: number) => void;
  onChange: (key: string, start: number, end: number) => void;
  onSelect: (key: string) => void;
  onReady: (controls: PlayerControls | null) => void;
  onTime?: (seconds: number) => void;
};

const SUGGESTION_PREFIX = "suggestion-";
const SPAN_PREFIX = "span-";
const HATCH =
  "repeating-linear-gradient(135deg, rgba(245, 166, 35, 0.35) 0 6px, rgba(245, 166, 35, 0.08) 6px 12px)";

function suggestionContent(): HTMLElement {
  const el = document.createElement("span");
  el.textContent = "laughter suggestion (PANNs)";
  el.className = "text-[10px] text-amber-900";
  return el;
}

/** Waveform with the machine's laughter suggestions (hatched, fixed) and the reviewed spans
 * (coloured, draggable and resizable). Dragging across empty waveform draws a new span. */
export function Waveform(props: Props) {
  const container = useRef<HTMLDivElement>(null);
  const ws = useRef<WaveSurfer | null>(null);
  const regions = useRef<RegionsPlugin | null>(null);
  const ready = useRef(false);
  // the latest props for wavesurfer's event handlers, which are bound once per audio file
  const latest = useRef(props);
  useEffect(() => {
    latest.current = props;
  });

  useEffect(() => {
    if (!container.current) return;
    const plugin = RegionsPlugin.create();
    const w = WaveSurfer.create({
      container: container.current,
      url: props.url,
      height: 110,
      waveColor: "#a3a3a3",
      progressColor: "#404040",
      cursorColor: "#dc2626",
      plugins: [plugin],
    });
    ws.current = w;
    regions.current = plugin;
    ready.current = false;
    plugin.enableDragSelection({ color: UNLABELLED_COLOUR });
    const offs = [
      w.on("decode", () => {
        ready.current = true;
        draw();
        latest.current.onReady({
          playPause: () => void w.playPause(),
          seek: (t) => {
            w.setTime(t);
          },
        });
      }),
      w.on("timeupdate", (t) => latest.current.onTime?.(t)),
      plugin.on("region-created", (r: Region) => {
        if (r.id.startsWith(SUGGESTION_PREFIX) || r.id.startsWith(SPAN_PREFIX)) return;
        // drawn by dragging: hand it to the parent, which adds the span and redraws
        const { start, end } = r;
        r.remove();
        latest.current.onCreate(start, end);
      }),
      plugin.on("region-updated", (r: Region) => {
        if (r.id.startsWith(SPAN_PREFIX))
          latest.current.onChange(r.id.slice(SPAN_PREFIX.length), r.start, r.end);
      }),
      plugin.on("region-clicked", (r: Region, e: MouseEvent) => {
        if (!r.id.startsWith(SPAN_PREFIX)) return;
        e.stopPropagation();
        latest.current.onSelect(r.id.slice(SPAN_PREFIX.length));
      }),
    ];
    return () => {
      offs.forEach((off) => off());
      latest.current.onReady(null);
      w.destroy();
      ws.current = null;
      regions.current = null;
    };
    // a new audio file means a new player; region changes are drawn by the effect below
  }, [props.url]);

  function draw() {
    const plugin = regions.current;
    if (!plugin || !ready.current) return;
    const { suggestions, spans, selected } = latest.current;
    plugin.clearRegions();
    suggestions.forEach((s, i) => {
      const r = plugin.addRegion({
        id: `${SUGGESTION_PREFIX}${i}`,
        start: s.start_seconds,
        end: s.end_seconds,
        drag: false,
        resize: false,
        color: "rgba(245, 166, 35, 0.2)",
        content: suggestionContent(),
      });
      if (r.element) {
        r.element.style.background = HATCH;
        r.element.style.pointerEvents = "none"; // never in the way of drawing spans
      }
    });
    spans.forEach((s) => {
      const info = labelInfo(s.label);
      const r = plugin.addRegion({
        id: `${SPAN_PREFIX}${s.key}`,
        start: s.start_s,
        end: s.end_s,
        color: info?.colour ?? UNLABELLED_COLOUR,
        content: info?.name ?? "pick a label",
      });
      if (r.element && s.key === selected) r.element.style.outline = "2px solid #171717";
    });
  }

  useEffect(draw, [props.spans, props.suggestions, props.selected, props.redraw]);

  return (
    <div
      ref={container}
      className="rounded border border-neutral-200 bg-white"
      data-testid="waveform"
    />
  );
}
