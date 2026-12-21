import type { NoiseFloorHistoryStats } from '../types';

/**
 * Othex: calm traffic charts for the Network page. Plain SVG, no axes
 * clutter: a label row on top and the shape below, sized to the card.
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
              opacity={i === buckets.length - 1 ? 1 : 0.7}
            />
          );
        })}
      </svg>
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
  const points = samples
    .map(
      (s) =>
        `${(((s.timestamp - t0) / dt) * W).toFixed(1)},${(H - 4 - ((s.noise_floor_dbm - lo) / span) * (H - 8)).toFixed(1)}`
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
      </svg>
    </figure>
  );
}
