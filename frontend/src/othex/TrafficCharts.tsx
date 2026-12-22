import { useState, type KeyboardEvent, type PointerEvent, type ReactNode } from 'react';

import type { NoiseFloorHistoryStats } from '../types';
import type { NetworkHops } from './stats/api';

/**
 * Othex: calm traffic charts for the Network page. Plain SVG, no axes
 * clutter: a label row on top, the shape, then a few muted time anchors
 * (latest on the right). Touch, hover or arrow keys read one bucket out.
 */

export interface HourBucket {
  timestamp: number;
  count: number;
}

const W = 600;
const H = 96;

function clock(ts: number) {
  return new Date(ts * 1000).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
}

function dayHour(ts: number) {
  return new Date(ts * 1000).toLocaleString([], { weekday: 'short', hour: 'numeric' });
}

/**
 * The server only returns hours that had packets; fill the quiet ones with
 * zero so the bars line up with the clock. Newest hour last.
 */
export function fillHours(
  buckets: HourBucket[],
  hours = 72,
  now = Date.now() / 1000
): HourBucket[] {
  const end = Math.floor(now / 3600) * 3600;
  const byHour = new Map<number, number>();
  for (const b of buckets) {
    const h = Math.floor(b.timestamp / 3600) * 3600;
    byHour.set(h, (byHour.get(h) ?? 0) + b.count);
  }
  const out: HourBucket[] = [];
  for (let i = hours - 1; i >= 0; i -= 1) {
    const t = end - i * 3600;
    out.push({ timestamp: t, count: byHour.get(t) ?? 0 });
  }
  return out;
}

/** Totals for the label line and the aria label. */
export function hourSummary(buckets: HourBucket[]) {
  if (buckets.length === 0)
    return { total: 0, peak: null as HourBucket | null, last: null as HourBucket | null };
  let peak = buckets[0];
  let total = 0;
  for (const b of buckets) {
    total += b.count;
    if (b.count > peak.count) peak = b;
  }
  return { total, peak, last: buckets[buckets.length - 1] };
}

/** Three to five evenly spaced anchor times from `from` to `to`, latest last. */
export function timeAnchors(from: number, to: number, count = 4): number[] {
  const n = Math.min(5, Math.max(3, count));
  if (!(to > from)) return [to];
  return Array.from({ length: n }, (_, i) => from + ((to - from) * i) / (n - 1));
}

export function TimeAxis({
  from,
  to,
  count = 4,
  label = clock,
  latest = 'Now',
}: {
  from: number;
  to: number;
  count?: number;
  label?: (ts: number) => string;
  /** Word for the right-most anchor. */
  latest?: string;
}) {
  const ticks = timeAnchors(from, to, count);
  return (
    <div
      className="flex justify-between gap-2 text-[11px] leading-4 text-faint tabular-nums"
      aria-hidden="true"
      data-testid="othex-time-axis"
    >
      {ticks.map((t, i) => (
        <span key={i} className="whitespace-nowrap">
          {i === ticks.length - 1 ? latest : label(t)}
        </span>
      ))}
    </div>
  );
}

/**
 * Chart body that answers touch, hover and arrow keys with a one-line
 * readout of the bucket under the finger. `draw` gets the picked index.
 */
function Scrub({
  count,
  label,
  readout,
  draw,
  idle,
}: {
  count: number;
  label: string;
  readout: (index: number) => string;
  draw: (picked: number | null) => ReactNode;
  idle: string;
}) {
  const [picked, setPicked] = useState<number | null>(null);
  const pick = (e: PointerEvent<HTMLDivElement>) => {
    const box = e.currentTarget.getBoundingClientRect();
    if (box.width <= 0) return;
    const ratio = Math.min(0.9999, Math.max(0, (e.clientX - box.left) / box.width));
    setPicked(Math.floor(ratio * count));
  };
  const onKey = (e: KeyboardEvent<HTMLDivElement>) => {
    const last = count - 1;
    const at = picked ?? last;
    let next: number | null = null;
    if (e.key === 'ArrowLeft') next = Math.max(0, at - 1);
    else if (e.key === 'ArrowRight') next = Math.min(last, at + 1);
    else if (e.key === 'Home') next = 0;
    else if (e.key === 'End') next = last;
    else if (e.key === 'Escape') {
      setPicked(null);
      return;
    }
    if (next == null) return;
    e.preventDefault();
    setPicked(next);
  };
  return (
    <>
      <div
        tabIndex={0}
        role="group"
        aria-label={`${label}. Arrow keys read each point.`}
        className="touch-pan-y rounded-sm outline-none focus-visible:ring-2 focus-visible:ring-ring"
        onPointerDown={pick}
        onPointerMove={(e) => {
          if (e.pointerType === 'mouse' || e.buttons) pick(e);
        }}
        onPointerLeave={(e) => {
          if (e.pointerType === 'mouse') setPicked(null);
        }}
        onFocus={() => setPicked((p) => p ?? count - 1)}
        onBlur={() => setPicked(null)}
        onKeyDown={onKey}
      >
        {draw(picked)}
      </div>
      <p className="min-h-4 text-xs leading-4 text-muted-foreground" aria-live="polite">
        {picked == null ? idle : readout(picked)}
      </p>
    </>
  );
}

function Marker({ index, count }: { index: number | null; count: number }) {
  if (index == null) return null;
  const x = ((index + 0.5) / count) * W;
  return (
    <line
      x1={x}
      x2={x}
      y1={0}
      y2={H}
      stroke="hsl(var(--foreground))"
      strokeOpacity={0.5}
      strokeWidth={1}
      vectorEffect="non-scaling-stroke"
    />
  );
}

export function PacketsPerHourChart({
  buckets: raw,
  now,
}: {
  buckets: HourBucket[];
  now?: number;
}) {
  // The server's 72 hours roll from now, so they touch 73 clock hours: keep
  // the leading partial hour instead of dropping its packets.
  const buckets = fillHours(raw, 73, now);
  const { total, peak, last } = hourSummary(buckets);
  if (!total || !peak) {
    return <p className="text-sm text-muted-foreground">No packets in the last 72 hours.</p>;
  }
  const max = Math.max(1, peak.count);
  const bw = W / buckets.length;
  const hours = 72;
  return (
    <figure className="space-y-1" data-testid="othex-packets-per-hour">
      <figcaption className="flex flex-wrap justify-between gap-x-3 text-xs text-muted-foreground">
        <span>
          Packets per hour, last {hours} hours · {total.toLocaleString()} total
        </span>
        <span>
          peak {peak.count.toLocaleString()} at {clock(peak.timestamp)}
          {last ? ` · this hour ${last.count.toLocaleString()}` : ''}
        </span>
      </figcaption>
      <Scrub
        count={buckets.length}
        label="Packets per hour"
        idle="Touch or hover the chart to read an hour."
        readout={(i) =>
          `${dayHour(buckets[i].timestamp)} · ${buckets[i].count.toLocaleString()} packet${buckets[i].count === 1 ? '' : 's'}`
        }
        draw={(picked) => (
          <svg
            viewBox={`0 0 ${W} ${H}`}
            preserveAspectRatio="none"
            className="h-24 w-full"
            role="img"
            aria-label={`Packets per hour over ${hours} hours: ${total} in total, peak ${peak.count}.`}
          >
            {buckets.map((b, i) => {
              const h = (b.count / max) * (H - 4);
              return (
                <rect
                  key={b.timestamp}
                  x={i * bw + 0.5}
                  y={H - h}
                  width={Math.max(1, bw - 1)}
                  height={h}
                  rx={1}
                  fill="hsl(var(--ox-tone-info))"
                  opacity={i === picked || i === buckets.length - 1 ? 1 : 0.7}
                />
              );
            })}
            <Marker index={picked} count={buckets.length} />
          </svg>
        )}
      />
      <TimeAxis
        from={buckets[0].timestamp}
        to={buckets[buckets.length - 1].timestamp}
        label={dayHour}
      />
    </figure>
  );
}

export function NoiseFloorChart({
  history,
}: {
  history: NoiseFloorHistoryStats | null | undefined;
}) {
  const samples = history?.samples ?? [];
  if (samples.length < 2) {
    return (
      <p className="text-sm text-muted-foreground">
        Not enough noise floor readings yet{samples.length === 1 ? ' (one so far)' : ''}.
      </p>
    );
  }
  const values = samples.map((s) => s.noise_floor_dbm);
  const lo = Math.min(...values);
  const hi = Math.max(...values);
  const span = Math.max(1, hi - lo);
  const t0 = samples[0].timestamp;
  const t1 = samples[samples.length - 1].timestamp;
  const dt = Math.max(1, t1 - t0);
  const xOf = (ts: number) => ((ts - t0) / dt) * W;
  const points = samples
    .map(
      (s) =>
        `${xOf(s.timestamp).toFixed(1)},${(H - 4 - ((s.noise_floor_dbm - lo) / span) * (H - 8)).toFixed(1)}`
    )
    .join(' ');
  const hours = Math.max(1, Math.round((history?.coverage_seconds ?? dt) / 3600));
  return (
    <figure className="space-y-1" data-testid="othex-noise-floor">
      <figcaption className="flex flex-wrap justify-between gap-x-3 text-xs text-muted-foreground">
        <span>
          Noise floor, last {hours} hour{hours === 1 ? '' : 's'} · {samples.length} readings
        </span>
        <span>
          {lo} to {hi} dBm
        </span>
      </figcaption>
      <Scrub
        count={samples.length}
        label="Noise floor"
        idle="Touch or hover the chart to read a sample."
        readout={(i) => `${clock(samples[i].timestamp)} · ${samples[i].noise_floor_dbm} dBm`}
        draw={(picked) => (
          <svg
            viewBox={`0 0 ${W} ${H}`}
            preserveAspectRatio="none"
            className="h-24 w-full"
            role="img"
            aria-label={`Noise floor between ${lo} and ${hi} dBm over ${hours} hours.`}
          >
            <polyline
              points={points}
              fill="none"
              stroke="hsl(var(--ox-tone-warn))"
              strokeWidth={2}
              vectorEffect="non-scaling-stroke"
              strokeLinejoin="round"
            />
            {picked != null && (
              <line
                x1={xOf(samples[picked].timestamp)}
                x2={xOf(samples[picked].timestamp)}
                y1={0}
                y2={H}
                stroke="hsl(var(--foreground))"
                strokeOpacity={0.5}
                strokeWidth={1}
                vectorEffect="non-scaling-stroke"
              />
            )}
          </svg>
        )}
      />
      <TimeAxis from={t0} to={t1} label={hours > 24 ? dayHour : clock} />
    </figure>
  );
}

/** Hop groups for the stacked bars: direct, 1, 2, 3 or more. */
export const HOP_GROUPS = [
  { id: 'direct', label: 'Direct', color: 'hsl(var(--ox-tone-ok))' },
  { id: '1', label: '1 hop', color: 'hsl(var(--ox-tone-info))' },
  { id: '2', label: '2 hops', color: 'hsl(var(--ox-tone-info) / 0.55)' },
  { id: '3+', label: '3+ hops', color: 'hsl(var(--ox-tone-warn))' },
] as const;

export interface HopHour {
  timestamp: number;
  /** null: nothing heard that hour (not the same as zero hops). */
  groups: [number, number, number, number] | null;
  total: number;
  p50: number | null;
}

export function hopHours(data: NetworkHops, hours = 73, now = Date.now() / 1000): HopHour[] {
  const end = Math.floor(now / 3600) * 3600;
  const byHour = new Map(data.buckets.map((b) => [b.hour, b]));
  const out: HopHour[] = [];
  for (let i = hours - 1; i >= 0; i -= 1) {
    const t = end - i * 3600;
    const b = byHour.get(t);
    if (!b || b.total === 0) {
      out.push({ timestamp: t, groups: null, total: 0, p50: null });
      continue;
    }
    const g: [number, number, number, number] = [0, 0, 0, 0];
    for (const [k, n] of Object.entries(b.hops)) {
      const hop = Number(k);
      if (!Number.isFinite(hop)) continue;
      g[Math.min(3, Math.max(0, hop))] += n;
    }
    out.push({ timestamp: t, groups: g, total: b.total, p50: b.p50 });
  }
  return out;
}

function hopsWord(h: number | null): string {
  if (h == null) return '—';
  if (h === 0) return 'direct';
  return `${h} hop${h === 1 ? '' : 's'}`;
}

/** How many hops flood packets took to reach this radio, per hour (stacked). */
export function HopsByHourChart({ data, now }: { data: NetworkHops; now?: number }) {
  const rows = hopHours(data, 73, now);
  const heard = rows.filter((r) => r.groups);
  if (heard.length === 0 || data.total === 0) {
    return (
      <p className="text-sm text-muted-foreground">No relayed packets in the last 72 hours.</p>
    );
  }
  const max = Math.max(1, ...heard.map((r) => r.total));
  const bw = W / rows.length;
  const peak = heard.reduce((a, b) => ((b.p50 ?? -1) > (a.p50 ?? -1) ? b : a), heard[0]);
  return (
    <figure className="space-y-1" data-testid="othex-hops-by-hour">
      <figcaption className="flex flex-wrap justify-between gap-x-3 text-xs text-muted-foreground">
        <span>Hops by hour, last 72 hours · median {hopsWord(data.p50)}</span>
        <span>
          longest median {hopsWord(peak.p50)} at {clock(peak.timestamp)}
        </span>
      </figcaption>
      <Scrub
        count={rows.length}
        label="Hops by hour"
        idle="Touch or hover the chart to read an hour. Gaps: nothing heard."
        readout={(i) => {
          const r = rows[i];
          if (!r.groups) return `${dayHour(r.timestamp)} · nothing heard`;
          const parts = HOP_GROUPS.map((g, j) => (r.groups![j] ? `${g.label} ${r.groups![j]}` : ''))
            .filter(Boolean)
            .join(', ');
          return `${dayHour(r.timestamp)} · median ${hopsWord(r.p50)} · ${parts}`;
        }}
        draw={(picked) => (
          <svg
            viewBox={`0 0 ${W} ${H}`}
            preserveAspectRatio="none"
            className="h-24 w-full"
            role="img"
            aria-label={`Hops by hour over 72 hours: ${data.total} relayed packets, median ${hopsWord(data.p50)}.`}
          >
            {rows.map((r, i) => {
              const x = i * bw + 0.5;
              const w = Math.max(1, bw - 1);
              if (!r.groups) {
                // Nothing heard: a faint stub on the baseline, unlike a direct bar.
                return (
                  <rect
                    key={r.timestamp}
                    data-missing="true"
                    x={x}
                    y={H - 1}
                    width={w}
                    height={1}
                    fill="hsl(var(--ox-tone-off))"
                    opacity={0.5}
                  />
                );
              }
              let y = H;
              return (
                <g key={r.timestamp} opacity={picked == null || picked === i ? 1 : 0.75}>
                  {r.groups.map((n, j) => {
                    if (!n) return null;
                    const h = (n / max) * (H - 4);
                    y -= h;
                    return (
                      <rect key={j} x={x} y={y} width={w} height={h} fill={HOP_GROUPS[j].color} />
                    );
                  })}
                </g>
              );
            })}
            <Marker index={picked} count={rows.length} />
          </svg>
        )}
      />
      <TimeAxis from={rows[0].timestamp} to={rows[rows.length - 1].timestamp} label={dayHour} />
      <ul
        aria-label="Hop colors"
        className="flex flex-wrap gap-x-3 gap-y-1 text-xs text-muted-foreground"
      >
        {HOP_GROUPS.map((g) => (
          <li key={g.id} className="inline-flex items-center gap-1.5">
            <span
              aria-hidden="true"
              className="inline-block h-2 w-2 rounded-full"
              style={{ background: g.color }}
            />
            {g.label}
          </li>
        ))}
      </ul>
    </figure>
  );
}
