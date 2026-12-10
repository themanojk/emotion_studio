import { useEffect, useRef } from "react";
import WaveSurfer from "wavesurfer.js";
import RegionsPlugin, { type Region } from "wavesurfer.js/dist/plugins/regions.esm.js";

import type { ClipRecord } from "@/api/hooks";
import { SUGGESTION_COLOUR, tint, UNLABELLED_COLOUR } from "@/lib/labels";
import { useTheme } from "@/lib/useTheme";

import { labelInfo, type DraftSpan } from "./spans";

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
  onPlaying?: (playing: boolean) => void;
};

const SUGGESTION_PREFIX = "suggestion-";
const SPAN_PREFIX = "span-";
const HATCH = `repeating-linear-gradient(135deg, ${tint(SUGGESTION_COLOUR, 45)} 0 6px, ${tint(SUGGESTION_COLOUR, 10)} 6px 12px)`;

/** Canvas colours come from the theme tokens (wavesurfer draws on a canvas, not with CSS). */
function themeColours() {
  const css = getComputedStyle(document.documentElement);
  const v = (name: string, fallback: string) => css.getPropertyValue(name).trim() || fallback;
  return {
    waveColor: v("--wave", "#a3a3a3"),
    progressColor: v("--wave-progress", "#4f39f6"),
    cursorColor: v("--destructive", "#dc2626"),
  };
}

function regionLabel(text: string, muted: boolean): HTMLElement {
  // regions live in wavesurfer's shadow DOM, out of Tailwind's reach; theme variables still apply
  const el = document.createElement("span");
  el.textContent = text;
  Object.assign(el.style, {
    display: "inline-block",
    margin: "4px",
    padding: "2px 6px",
    borderRadius: "4px",
    fontSize: "10px",
    fontWeight: "500",
    lineHeight: "1.2",
    whiteSpace: "nowrap",
    background: "color-mix(in oklch, var(--background) 85%, transparent)",
    color: muted ? "var(--muted-foreground)" : "var(--foreground)",
  });
  return el;
}

/** Waveform with the machine's laughter suggestions (hatched, fixed) and the reviewed spans
 * (coloured, draggable and resizable). Dragging across empty waveform draws a new span. */
export function Waveform(props: Props) {
  const container = useRef<HTMLDivElement>(null);
  const ws = useRef<WaveSurfer | null>(null);
  const regions = useRef<RegionsPlugin | null>(null);
  const ready = useRef(false);
  const { resolved: theme } = useTheme();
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
      height: 128,
      barWidth: 2,
      barGap: 1,
      barRadius: 2,
      ...themeColours(),
      plugins: [plugin],
    });
    ws.current = w;
    regions.current = plugin;
    ready.current = false;
    plugin.enableDragSelection({ color: tint(UNLABELLED_COLOUR, 25) });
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
      w.on("play", () => latest.current.onPlaying?.(true)),
      w.on("pause", () => latest.current.onPlaying?.(false)),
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
      latest.current.onPlaying?.(false);
      w.destroy();
      ws.current = null;
      regions.current = null;
    };
    // a new audio file means a new player; region changes are drawn by the effect below
  }, [props.url]);

  // repaint the canvas when the theme changes
  useEffect(() => {
    ws.current?.setOptions(themeColours());
  }, [theme]);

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
        color: tint(SUGGESTION_COLOUR, 20),
        content: regionLabel("laughter suggestion (PANNs)", true),
      });
      if (r.element) {
        r.element.style.background = HATCH;
        r.element.style.pointerEvents = "none"; // never in the way of drawing spans
      }
    });
    spans.forEach((s) => {
      const info = labelInfo(s.label);
      const colour = info?.colour ?? UNLABELLED_COLOUR;
      const r = plugin.addRegion({
        id: `${SPAN_PREFIX}${s.key}`,
        start: s.start_s,
        end: s.end_s,
        color: tint(colour, s.key === selected ? 30 : 20),
        content: info?.name ?? "pick a label",
      });
      if (r.content instanceof HTMLElement)
        Object.assign(r.content.style, { fontSize: "11px", fontWeight: "500" });
      if (r.element) {
        r.element.style.borderBottom = `3px solid ${colour}`;
        if (s.key === selected) r.element.style.outline = "2px solid var(--foreground)";
      }
    });
  }

  useEffect(draw, [props.spans, props.suggestions, props.selected, props.redraw]);

  return (
    <div
      ref={container}
      className="rounded-lg border bg-muted/30 px-2 py-1"
      data-testid="waveform"
    />
  );
}
