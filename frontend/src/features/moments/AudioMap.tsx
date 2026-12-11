import { MinusIcon, RotateCcwIcon, ZoomInIcon } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";

import { sourceAudioUrl } from "@/api/client";
import { useAudioMap, type AudioMapData, type Moment } from "@/api/hooks";
import { QueryState } from "@/components/QueryState";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { hhmmss } from "@/lib/format";

import { cleanupNotes } from "./cleanup";

type View = { start: number; end: number };
type Row = { key: string; label: string; height: number; colour?: string; hint?: string };

const WAVE_H = 120;
const LEVELS_H = 72;
const SPECTRUM_H = 140;
const LANE_H = 28;
const THIN_H = 18;
const DB_FLOOR = -80; // the levels row spans -80..0 dBFS
const DECISION_COLOURS: Record<Moment["decision"], string> = {
  accepted: "#22c55e",
  rejected: "#ef4444",
  pending: "#f5a623",
  needs_review: "#eab308",
};

type RGB = [number, number, number];
const STOPS: [number, RGB][] = [
  [0, [8, 8, 24]],
  [0.3, [60, 20, 110]],
  [0.55, [180, 50, 110]],
  [0.8, [250, 140, 40]],
  [1, [252, 250, 190]],
];

/** A spectrogram colour ramp (near black → purple → orange → pale yellow), 256 entries. */
const RAMP: RGB[] = Array.from({ length: 256 }, (_, i) => {
  const x = i / 255;
  let [a, ca]: [number, RGB] = [0, [0, 0, 0]];
  let [b, cb]: [number, RGB] = [1, [255, 255, 255]];
  for (const [at, c] of STOPS) {
    if (at <= x) [a, ca] = [at, c];
    if (at >= x) {
      [b, cb] = [at, c];
      break;
    }
  }
  const f = b === a ? 0 : (x - a) / (b - a);
  return [
    Math.round(ca[0] + (cb[0] - ca[0]) * f),
    Math.round(ca[1] + (cb[1] - ca[1]) * f),
    Math.round(ca[2] + (cb[2] - ca[2]) * f),
  ];
});

function pct(v: number) {
  return `${(v * 100).toFixed(v < 0.01 && v > 0 ? 1 : 0)}%`;
}

/** The recording at a glance: waveform, loudness and noise floor, a spectrogram, who speaks when,
 * laughter, music, crowd, silence and clipping, on one time axis. Drag to zoom in, click to listen
 * from there. Drawn from the analysis; nothing is processed again. */
export function AudioMap({
  sourceId,
  moments = [],
  onPickMoment,
}: {
  sourceId: number;
  moments?: Moment[];
  onPickMoment?: (id: number) => void;
}) {
  const [views, setViews] = useState<View[]>([]); // zoom history; empty = the whole recording
  const view = views[views.length - 1];
  const { data, isPending, error } = useAudioMap(sourceId, view);
  const audio = useRef<HTMLAudioElement>(null);
  const [now, setNow] = useState(0);

  function seek(t: number) {
    const el = audio.current;
    if (!el) return;
    el.currentTime = t;
    void el.play().catch(() => undefined);
  }

  return (
    <Card className="gap-4 p-4" aria-labelledby="audio-map-title">
      <div className="flex flex-wrap items-center gap-2">
        <h2 id="audio-map-title" className="font-semibold">
          Audio map
        </h2>
        {data && (
          <span className="text-sm text-muted-foreground">
            {view
              ? `${hhmmss(data.start_s)} – ${hhmmss(data.end_s)} of ${hhmmss(data.duration_s)}`
              : `the whole recording, ${hhmmss(data.duration_s)}`}
            {" · drag across the map to zoom in, click to listen from there"}
          </span>
        )}
        <div className="ml-auto flex gap-2">
          <Button
            variant="outline"
            size="sm"
            disabled={!data}
            title="Zoom in on a minute around where playback is"
            onClick={() => {
              const d = data;
              if (!d) return;
              const start = Math.max(0, Math.min(now - 30, d.duration_s - 60));
              setViews([...views, { start, end: Math.min(d.duration_s, start + 60) }]);
            }}
          >
            <ZoomInIcon aria-hidden /> Around playback
          </Button>
          <Button
            variant="outline"
            size="sm"
            disabled={!views.length}
            onClick={() => setViews(views.slice(0, -1))}
          >
            <MinusIcon aria-hidden /> Zoom out
          </Button>
          <Button variant="ghost" size="sm" disabled={!views.length} onClick={() => setViews([])}>
            <RotateCcwIcon aria-hidden /> Whole recording
          </Button>
        </div>
      </div>
      {/* eslint-disable-next-line jsx-a11y/media-has-caption -- the whole recording; its moments and clips carry the words */}
      <audio
        ref={audio}
        controls
        preload="none"
        className="w-full"
        src={sourceAudioUrl(sourceId)}
        aria-label="The recording (16 kHz, as analysed)"
        onTimeUpdate={(e) => setNow(e.currentTarget.currentTime)}
      />
      <QueryState
        isPending={isPending && !data}
        error={error}
        skeleton={<Skeleton className="h-[36rem] w-full" />}
      >
        {data && (
          <>
            <Tracks
              data={data}
              now={now}
              moments={moments}
              onSeek={seek}
              onZoom={(v) => setViews([...views, v])}
              onPickMoment={onPickMoment}
            />
            <Summary data={data} zoomed={view !== undefined} />
          </>
        )}
      </QueryState>
    </Card>
  );
}

function Summary({ data, zoomed }: { data: AudioMapData; zoomed: boolean }) {
  const s = data.summary;
  const notes = cleanupNotes(s, data.end_s - data.start_s);
  const voices = data.voices.filter((v) => s.voice_seconds[v.label] !== undefined);
  const stat = (label: string, value: string, colour?: string, title?: string) => (
    <div key={label} className="rounded-md border px-3 py-2" title={title}>
      <div className="flex items-center gap-1.5 text-xs text-muted-foreground">
        {colour && <span className="size-2 rounded-full" style={{ background: colour }} />}
        {label}
      </div>
      <div className="font-medium tabular-nums">{value}</div>
    </div>
  );
  return (
    <div className="space-y-3">
      <h3 className="text-sm font-medium">{zoomed ? "In this stretch" : "In the recording"}</h3>
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 lg:grid-cols-6">
        {stat("Speech", pct(s.speech))}
        {voices.map((v) =>
          stat(
            v.name,
            hhmmss(s.voice_seconds[v.label] ?? 0),
            v.colour,
            `Analysis label ${v.label}`,
          ),
        )}
        {stat("Two at once", pct(s.overlap), "#ef4444")}
        {stat("Laughter", pct(s.laugh), "#f5a623")}
        {stat("Music", pct(s.music), "#8b5cf6")}
        {stat("Crowd, applause", pct(s.crowd), "#06b6d4")}
        {stat("Silence", pct(s.silence))}
        {stat(
          "Speech level",
          s.speech_db === null ? "—" : `${s.speech_db} dBFS`,
          undefined,
          "Typical loudness while someone speaks",
        )}
        {stat(
          "Noise floor",
          s.noise_floor_db === null ? "—" : `${s.noise_floor_db} dBFS`,
          undefined,
          "The background in the quietest moments: room tone, hiss, hum",
        )}
        {stat(
          "Speech above noise",
          s.snr_db === null ? "—" : `${s.snr_db} dB`,
          undefined,
          "Signal-to-noise ratio: above 25 dB is clean, below 15 dB is noisy",
        )}
        {stat(
          "Clipping",
          `${s.clipped_s.toFixed(s.clipped_s < 1 ? 2 : 1)} s`,
          "#dc2626",
          "Time at full scale: peaks that are likely distorted",
        )}
      </div>
      {notes.length > 0 && (
        <div>
          <h3 className="mb-1 text-sm font-medium">For cleanup</h3>
          <ul className="list-disc space-y-1 pl-5 text-sm">
            {notes.map((n) => (
              <li key={n.key} className={n.level === "warn" ? "" : "text-muted-foreground"}>
                {n.text}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

function Tracks({
  data,
  now,
  moments,
  onSeek,
  onZoom,
  onPickMoment,
}: {
  data: AudioMapData;
  now: number;
  moments: Moment[];
  onSeek: (t: number) => void;
  onZoom: (v: View) => void;
  onPickMoment?: (id: number) => void;
}) {
  const wrap = useRef<HTMLDivElement>(null);
  const canvas = useRef<HTMLCanvasElement>(null);
  const [width, setWidth] = useState(0);
  const [hover, setHover] = useState<number | null>(null); // x in px
  const [drag, setDrag] = useState<{ from: number; to: number } | null>(null);

  const rows = useMemo<Row[]>(() => {
    const out: Row[] = [
      {
        key: "wave",
        label: "Waveform",
        height: WAVE_H,
        hint: "Light: peaks; dark: RMS; red ticks: clipping",
      },
      {
        key: "levels",
        label: "Loudness · noise",
        height: LEVELS_H,
        hint: "Line: loudness; shaded: the noise floor (−80 to 0 dBFS)",
      },
      { key: "spectrum", label: "Spectrum", height: SPECTRUM_H, hint: "40 Hz (bottom) to 8 kHz" },
    ];
    for (const v of data.voices)
      out.push({ key: `voice:${v.label}`, label: v.name, height: LANE_H, colour: v.colour });
    out.push({ key: "overlap", label: "Two at once", height: THIN_H, colour: "#ef4444" });
    for (const s of data.sounds)
      out.push({ key: `sound:${s.key}`, label: s.label, height: LANE_H, colour: s.colour });
    if (moments.length)
      out.push({ key: "moments", label: "Laugh moments", height: LANE_H, hint: "Click to open" });
    out.push({ key: "silence", label: "Silence", height: THIN_H, colour: "#64748b" });
    return out;
  }, [data, moments.length]);
  const height = rows.reduce((h, r) => h + r.height + 2, 0) + 20;

  useEffect(() => {
    const el = wrap.current;
    if (!el) return;
    const ro = new ResizeObserver(([e]) => setWidth(Math.floor(e?.contentRect.width ?? 0)));
    ro.observe(el);
    setWidth(el.clientWidth);
    return () => ro.disconnect();
  }, []);

  useEffect(() => {
    const c = canvas.current;
    const ctx = c?.getContext("2d");
    if (!c || !ctx || width <= 0) return;
    const dpr = window.devicePixelRatio || 1;
    c.width = width * dpr;
    c.height = height * dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    draw(ctx, data, rows, moments, width, height);
  }, [data, rows, moments, width, height]);

  const span = data.end_s - data.start_s;
  const timeAt = (x: number) => data.start_s + (x / Math.max(1, width)) * span;
  const xOf = (t: number) => ((t - data.start_s) / span) * width;
  const local = (e: React.MouseEvent) => e.clientX - e.currentTarget.getBoundingClientRect().left;

  function momentAt(x: number, y: number) {
    let top = 0;
    for (const r of rows) {
      if (r.key === "moments")
        return y >= top && y < top + r.height
          ? moments.find((m) => xOf(m.start_s) - 3 <= x && x <= xOf(m.end_s) + 3)
          : undefined;
      top += r.height + 2;
    }
    return undefined;
  }

  return (
    <div className="flex gap-2 select-none">
      <div className="w-44 shrink-0 text-sm" aria-hidden>
        {rows.map((r) => (
          <div
            key={r.key}
            style={{ height: r.height, marginBottom: 2 }}
            className="flex items-center gap-1.5 truncate text-muted-foreground"
            title={r.hint ?? r.label}
          >
            {r.colour && (
              <span className="size-2 shrink-0 rounded-full" style={{ background: r.colour }} />
            )}
            <span className="truncate">{r.label}</span>
          </div>
        ))}
      </div>
      <div ref={wrap} className="relative min-w-0 flex-1">
        <canvas
          ref={canvas}
          role="img"
          aria-label={`Audio map from ${hhmmss(data.start_s)} to ${hhmmss(data.end_s)}`}
          style={{ width: "100%", height }}
          className="block cursor-crosshair"
          onMouseMove={(e) => {
            const x = local(e);
            setHover(x);
            if (drag) setDrag({ ...drag, to: x });
          }}
          onMouseLeave={() => {
            setHover(null);
            setDrag(null);
          }}
          onMouseDown={(e) => setDrag({ from: local(e), to: local(e) })}
          onMouseUp={(e) => {
            const x = local(e);
            const y = e.clientY - e.currentTarget.getBoundingClientRect().top;
            const d = drag;
            setDrag(null);
            if (d && Math.abs(x - d.from) > 6) {
              const [a, b] = [timeAt(Math.min(d.from, x)), timeAt(Math.max(d.from, x))];
              onZoom({ start: a, end: Math.max(b, a + 2) });
              return;
            }
            const m = momentAt(x, y);
            if (m && onPickMoment) onPickMoment(m.id);
            else onSeek(timeAt(x));
          }}
        />
        {drag && Math.abs(drag.to - drag.from) > 6 && (
          <div
            className="pointer-events-none absolute top-0 border-x border-primary bg-primary/15"
            style={{
              left: Math.min(drag.from, drag.to),
              width: Math.abs(drag.to - drag.from),
              height: height - 20,
            }}
          />
        )}
        {now >= data.start_s && now <= data.end_s && (
          <div
            className="pointer-events-none absolute top-0 w-px bg-white"
            style={{ left: xOf(now), height: height - 20 }}
          />
        )}
        {hover !== null && !drag && (
          <HoverInfo data={data} x={hover} width={width} t={timeAt(hover)} />
        )}
      </div>
    </div>
  );
}

function HoverInfo({
  data,
  x,
  width,
  t,
}: {
  data: AudioMapData;
  x: number;
  width: number;
  t: number;
}) {
  const i = Math.min(
    data.levels.peak.length - 1,
    Math.max(0, Math.floor((t - data.start_s) / data.bin_s)),
  );
  const who = data.turns.filter((u) => u.start_s <= t && t < u.end_s).map((u) => u.label);
  const names = who.map((l) => data.voices.find((v) => v.label === l)?.name ?? l);
  return (
    <>
      <div
        className="pointer-events-none absolute top-0 bottom-5 w-px bg-foreground/40"
        style={{ left: x }}
      />
      <div
        role="status"
        className="pointer-events-none absolute top-1 z-10 min-w-44 rounded-md border bg-popover px-2 py-1.5 text-xs shadow-md"
        style={x > width - 200 ? { right: width - x + 8 } : { left: x + 8 }}
      >
        <div className="font-medium tabular-nums">{hhmmss(t)}</div>
        <div>{names.length ? names.join(" + ") : "Nobody speaking"}</div>
        <div className="text-muted-foreground tabular-nums">
          {data.levels.loudness_db[i]} dBFS · noise {data.levels.noise_db[i]} dBFS
        </div>
        {data.sounds.map((s) => (
          <div key={s.key} className="tabular-nums">
            {s.label}: {Math.round((s.values[i] ?? 0) * 100)}%
            {(s.values[i] ?? 0) >= s.threshold ? " ●" : ""}
          </div>
        ))}
        {(data.levels.clipped[i] ?? 0) > 0 && <div className="text-red-500">Clipping</div>}
      </div>
    </>
  );
}

function draw(
  ctx: CanvasRenderingContext2D,
  data: AudioMapData,
  rows: Row[],
  moments: Moment[],
  width: number,
  height: number,
) {
  ctx.clearRect(0, 0, width, height);
  const n = data.levels.peak.length;
  const span = data.end_s - data.start_s;
  const bw = width / n;
  const xOf = (t: number) => ((t - data.start_s) / span) * width;
  const voiceRow = new Map(data.voices.map((v) => [v.label, v]));
  let top = 0;
  for (const r of rows) {
    const h = r.height;
    ctx.fillStyle = "rgba(127,127,127,0.07)";
    ctx.fillRect(0, top, width, h);
    if (r.key === "wave") {
      const mid = top + h / 2;
      // peaks light, the RMS (what the ear hears as loud) darker inside
      for (const [values, colour] of [
        [data.levels.peak, "rgba(148,163,184,0.45)"],
        [data.levels.rms, "#94a3b8"],
      ] as const) {
        ctx.fillStyle = colour;
        for (let i = 0; i < n; i++) {
          const a = Math.min(1, values[i] ?? 0) * (h / 2);
          ctx.fillRect(i * bw, mid - a, Math.max(1, bw), Math.max(1, a * 2));
        }
      }
      ctx.fillStyle = "#dc2626";
      for (let i = 0; i < n; i++)
        if ((data.levels.clipped[i] ?? 0) > 0) ctx.fillRect(i * bw, top, Math.max(1.5, bw), 4);
    } else if (r.key === "levels") {
      // 0 dBFS at the top, DB_FLOOR at the bottom
      const yy = (db: number) => top + (Math.min(0, Math.max(DB_FLOOR, db)) / DB_FLOOR) * h;
      ctx.fillStyle = "rgba(239,68,68,0.35)";
      for (let i = 0; i < n; i++) {
        const v = yy(data.levels.noise_db[i] ?? DB_FLOOR);
        ctx.fillRect(i * bw, v, Math.max(1, bw), top + h - v);
      }
      ctx.strokeStyle = "#38bdf8";
      ctx.lineWidth = 1;
      ctx.beginPath();
      for (let i = 0; i < n; i++) {
        const v = yy(data.levels.loudness_db[i] ?? DB_FLOOR);
        if (i === 0) ctx.moveTo(0, v);
        else ctx.lineTo(i * bw + bw / 2, v);
      }
      ctx.stroke();
    } else if (r.key === "spectrum") {
      drawSpectrum(ctx, data, top, width, h);
    } else if (r.key.startsWith("voice:")) {
      const label = r.key.slice(6);
      ctx.fillStyle = voiceRow.get(label)?.colour ?? "#3b82f6";
      for (const u of data.turns)
        if (u.label === label) {
          const a = xOf(u.start_s);
          ctx.fillRect(a, top + 2, Math.max(1, xOf(u.end_s) - a), h - 4);
        }
    } else if (r.key === "overlap") {
      ctx.fillStyle = "#ef4444";
      for (const o of data.overlaps) {
        const a = xOf(o.start_s);
        ctx.fillRect(a, top + 2, Math.max(1, xOf(o.end_s) - a), h - 4);
      }
    } else if (r.key.startsWith("sound:")) {
      const s = data.sounds.find((x) => `sound:${x.key}` === r.key);
      if (s) {
        for (let i = 0; i < n; i++) {
          const v = s.values[i] ?? 0;
          if (v < 0.02) continue;
          // faint below the threshold, solid above it
          ctx.globalAlpha = v >= s.threshold ? 1 : Math.min(0.5, v / s.threshold) * 0.6;
          ctx.fillStyle = s.colour;
          ctx.fillRect(i * bw, top + 2, Math.max(1, bw), h - 4);
        }
        ctx.globalAlpha = 1;
      }
    } else if (r.key === "moments") {
      for (const m of moments) {
        if (m.end_s < data.start_s || m.start_s > data.end_s) continue;
        const a = xOf(m.start_s);
        ctx.fillStyle = DECISION_COLOURS[m.decision];
        ctx.fillRect(a, top + 2, Math.max(3, xOf(m.end_s) - a), h - 4);
      }
    } else if (r.key === "silence") {
      ctx.fillStyle = "#64748b";
      for (let i = 0; i < n; i++) {
        const v = data.levels.silence[i] ?? 0;
        if (v <= 0.05) continue;
        ctx.globalAlpha = v;
        ctx.fillRect(i * bw, top + 2, Math.max(1, bw), h - 4);
      }
      ctx.globalAlpha = 1;
    }
    top += h + 2;
  }
  // the time axis
  ctx.fillStyle = "rgba(127,127,127,0.9)";
  ctx.font = "12px ui-sans-serif, system-ui, sans-serif";
  ctx.textBaseline = "top";
  const steps = [1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600];
  const step = steps.find((s) => (s / span) * width >= 80) ?? 3600;
  for (let t = Math.ceil(data.start_s / step) * step; t <= data.end_s; t += step) {
    const x = xOf(t);
    ctx.fillRect(x, top, 1, 4);
    const label = hhmmss(t);
    ctx.fillText(label, Math.min(width - 40, Math.max(0, x - 18)), top + 5);
  }
}

function drawSpectrum(
  ctx: CanvasRenderingContext2D,
  data: AudioMapData,
  top: number,
  width: number,
  h: number,
) {
  const sp = data.levels.spectrum;
  const bands = sp.bands_hz.length;
  if (!sp.data || !bands || typeof document === "undefined") return;
  const bytes = Uint8Array.from(atob(sp.data), (c) => c.charCodeAt(0));
  const bins = Math.floor(bytes.length / bands);
  const off = document.createElement("canvas");
  off.width = bins;
  off.height = bands;
  const octx = off.getContext("2d");
  if (!octx) return;
  const img = octx.createImageData(bins, bands);
  for (let b = 0; b < bins; b++)
    for (let k = 0; k < bands; k++) {
      const [r, g, bl] = RAMP[bytes[b * bands + k] ?? 0] ?? [0, 0, 0];
      const p = ((bands - 1 - k) * bins + b) * 4; // low pitches at the bottom
      img.data[p] = r;
      img.data[p + 1] = g;
      img.data[p + 2] = bl;
      img.data[p + 3] = 255;
    }
  octx.putImageData(img, 0, 0);
  ctx.imageSmoothingEnabled = true;
  ctx.drawImage(off, 0, top, width, h);
}
