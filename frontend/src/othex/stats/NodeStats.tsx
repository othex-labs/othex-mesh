import { useState, type ReactNode } from 'react';

import { cn } from '@/lib/utils';
import { HopChain, type HopChainNode } from '../HopChain';
import { TimeAxis } from '../TrafficCharts';
import { timeAgo } from '../format';
import { othexApi, type NodeMeta } from '../networkApi';
import {
  deliveryPercent,
  hopCount,
  type LikelyRoute,
  type NodeStats,
  type NumberSummary,
} from './api';

/**
 * Othex 1.2.0: per-node mesh statistics on the node page. Everything counts
 * what this server heard; a dash means no reading (not zero).
 */

/** "12 packets today · heard by 3", or null before the stats load. */
export function nodeTodayLine(stats: NodeStats | null | undefined): string | null {
  if (!stats) return null;
  const { packets, heard_by } = stats.today;
  return `${packets.toLocaleString()} packet${packets === 1 ? '' : 's'} today · heard by ${heard_by}`;
}

/** Closed summary for the Path history section. */
export function pathHistorySummary(stats: NodeStats | null | undefined, routes: number): string {
  const parts: string[] = [];
  if (stats && stats.hops.n > 0) parts.push(`Median ${hopCount(stats.hops.median).toLowerCase()}`);
  if (routes) parts.push(`${routes} advert route${routes === 1 ? '' : 's'}`);
  return parts.length ? parts.join(' · ') : 'No routes recorded yet';
}

/** Noon UTC of a YYYY-MM-DD day, so the label never slips a day. */
export function dayTs(day: string): number {
  const t = Date.parse(`${day}T12:00:00Z`);
  return Number.isFinite(t) ? t / 1000 : 0;
}

export function dayLabel(ts: number): string {
  return new Date(ts * 1000).toLocaleDateString([], { month: 'short', day: 'numeric' });
}

const W = 600;
const H = 80;

/** Daily median hops as bars; days with nothing heard are faint stubs. */
export function HopTrend({ daily }: { daily: NodeStats['daily'] }) {
  const days = daily.slice(-30);
  const values = days.map((d) => d.hops_p50);
  const known = values.filter((v): v is number => v != null);
  if (known.length < 2) {
    return (
      <p className="text-xs text-muted-foreground">
        Not enough days with hop readings for a trend yet.
      </p>
    );
  }
  const max = Math.max(1, ...known);
  const bw = W / days.length;
  return (
    <figure className="space-y-1" data-testid="othex-hop-trend">
      <figcaption className="text-xs text-muted-foreground">
        Hop trend, median per day · {days.length} days
      </figcaption>
      <svg
        viewBox={`0 0 ${W} ${H}`}
        preserveAspectRatio="none"
        className="h-20 w-full"
        role="img"
        aria-label={`Median hops per day over ${days.length} days, between ${Math.min(...known)} and ${Math.max(...known)}.`}
      >
        {days.map((d, i) => {
          const x = i * bw + 0.5;
          const w = Math.max(1, bw - 1);
          if (d.hops_p50 == null) {
            return (
              <rect
                key={d.day}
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
          // A direct day still gets a short bar so it reads apart from "no data".
          const h = Math.max(3, (d.hops_p50 / max) * (H - 6));
          return (
            <rect
              key={d.day}
              x={x}
              y={H - h}
              width={w}
              height={h}
              rx={1}
              fill={d.hops_p50 === 0 ? 'hsl(var(--ox-tone-ok))' : 'hsl(var(--ox-tone-info))'}
              opacity={0.8}
            >
              <title>{`${d.day}: ${hopCount(d.hops_p50)}`}</title>
            </rect>
          );
        })}
      </svg>
      <TimeAxis
        from={dayTs(days[0].day)}
        to={dayTs(days[days.length - 1].day)}
        label={dayLabel}
        latest="Today"
      />
    </figure>
  );
}

function rangeText(s: NumberSummary, unit: string): string {
  if (!s.n || s.median == null) return 'no readings';
  const r = (v: number | null) => (v == null ? '—' : `${Math.round(v * 10) / 10}`);
  return `median ${r(s.median)} ${unit} (${r(s.min)} to ${r(s.max)}) · ${s.n} reading${s.n === 1 ? '' : 's'}`;
}

function Cell({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex min-h-16 min-w-0 flex-col justify-center rounded-othex bg-surface-1 px-3 py-2">
      <span className="text-xs text-muted-foreground">{label}</span>
      <span className="whitespace-nowrap text-lg leading-tight text-foreground tabular-nums">
        {value}
      </span>
    </div>
  );
}

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex min-h-11 flex-wrap items-center justify-between gap-x-3 gap-y-0.5 rounded-othex bg-surface-1 px-3 py-2 text-sm">
      <span className="text-muted-foreground">{label}</span>
      <span className="min-w-0 text-right text-foreground">{children}</span>
    </div>
  );
}

/** The likely route as a hop chain: this node, the repeaters, this radio. */
export function likelyRouteChain(
  route: NonNullable<LikelyRoute['route']>,
  node: HopChainNode,
  me: HopChainNode
): HopChainNode[] {
  return [
    { ...node, id: 'from', role: 'start' },
    ...route.repeaters.map((r, i) => ({
      id: `r-${i}-${r.prefix}`,
      publicKey: r.public_key,
      name: r.name,
      prefix: r.prefix,
      role: 'hop' as const,
      unknown: !r.public_key && !route.ambiguous,
      ambiguous: !r.public_key && route.ambiguous,
    })),
    { ...me, id: 'to', role: 'end' },
  ];
}

/** " (40%)", or nothing when the server had no total to share it from. */
function sharePart(share: number | null): string {
  return share == null || !Number.isFinite(share) ? '' : ` (${Math.round(share * 100)}%)`;
}

export function LikelyRouteView({
  route,
  node,
  me,
  onOpenNode,
}: {
  route: LikelyRoute;
  node: HopChainNode;
  me: HopChainNode;
  onOpenNode: (publicKey: string) => void;
}) {
  const r = route.route;
  if (!r) {
    return (
      <p className="text-sm text-muted-foreground">No route seen in the last {route.days} days.</p>
    );
  }
  // Advert counts are the radio's running totals per path (all time); packets
  // are counted in the window.
  const counted =
    route.source === 'adverts'
      ? `${r.count} adverts on this path, all time`
      : `${r.count} of packets in ${route.days} days`;
  return (
    <div className="space-y-1" data-testid="othex-likely-route">
      <p className="text-sm text-foreground">
        Likely route · {hopCount(r.hops).toLowerCase()}
        <span className="text-muted-foreground">
          {' '}
          · {counted}
          {sharePart(r.share)}
          {r.last_at ? ` · last ${timeAgo(r.last_at)}` : ''}
        </span>
      </p>
      <HopChain
        nodes={likelyRouteChain(r, node, me)}
        label="Likely route"
        onOpenNode={onOpenNode}
      />
      {r.ambiguous ? (
        <p className="text-xs text-muted-foreground">
          Some hops match more than one repeater; those are marked uncertain.
        </p>
      ) : null}
      {route.alternatives.length ? (
        <p className="text-xs text-muted-foreground">
          Also seen:{' '}
          {route.alternatives
            .slice(0, 3)
            .map((a) => `${hopCount(a.hops).toLowerCase()}${sharePart(a.share)}`)
            .join(', ')}
        </p>
      ) : null}
    </div>
  );
}

/** Path history summary: median/best/worst, trend, route changes, route, signal, DMs. */
export function NodePathStats({
  stats,
  statsError,
  route,
  node,
  me,
  onOpenNode,
}: {
  stats: NodeStats | null;
  statsError: string | null;
  route: LikelyRoute | null;
  node: HopChainNode;
  me: HopChainNode;
  onOpenNode: (publicKey: string) => void;
}) {
  if (!stats) {
    return (
      <p className="text-sm text-muted-foreground">
        {statsError ? `Stats unavailable right now (${statsError}).` : 'Loading stats'}
      </p>
    );
  }
  const lastChange = [...stats.daily].reverse().find((d) => d.route_changes > 0);
  const d = stats.delivery;
  return (
    <div className="space-y-3" data-testid="othex-node-path-stats">
      <div className="grid grid-cols-3 gap-2">
        <Cell label="Median" value={hopCount(stats.hops.median)} />
        <Cell label="Best" value={hopCount(stats.hops.best)} />
        <Cell label="Worst" value={hopCount(stats.hops.worst)} />
      </div>
      <p className="text-xs text-muted-foreground">
        From {stats.hops.n.toLocaleString()} packet{stats.hops.n === 1 ? '' : 's'} heard in{' '}
        {stats.detail_days} days.
      </p>
      <HopTrend daily={stats.daily} />
      <div className="space-y-1">
        <Row label="Route changes">
          {stats.route_changes} in {stats.days} days
        </Row>
        {lastChange ? (
          <p className="px-3 text-xs text-muted-foreground">
            Latest change {dayLabel(dayTs(lastChange.day))}
          </p>
        ) : null}
      </div>
      {route ? <LikelyRouteView route={route} node={node} me={me} onOpenNode={onOpenNode} /> : null}
      <div className="space-y-1">
        <Row label="SNR">{rangeText(stats.snr, 'dB')}</Row>
        <Row label="RSSI">{rangeText(stats.rssi, 'dBm')}</Row>
        <Row label="Direct messages">
          {d.sent || d.pending ? (
            <>
              {deliveryPercent(d)} delivered · {d.acked} of {d.sent}
              {d.pending ? ` · ${d.pending} waiting` : ''}
              {d.rtt_p50_ms != null ? ` · reply ${(d.rtt_p50_ms / 1000).toFixed(1)} s` : ''}
            </>
          ) : (
            <span className="text-muted-foreground">None sent in {stats.days} days</span>
          )}
        </Row>
      </div>
    </div>
  );
}

/** Choices for "Call it quiet after" (seconds; 0 = automatic). */
export const QUIET_AFTER_CHOICES: { value: number; label: string }[] = [
  { value: 0, label: 'Auto' },
  { value: 15 * 60, label: '15 min' },
  { value: 30 * 60, label: '30 min' },
  { value: 3600, label: '1 hour' },
  { value: 2 * 3600, label: '2 hours' },
  { value: 6 * 3600, label: '6 hours' },
  { value: 12 * 3600, label: '12 hours' },
  { value: 86400, label: '1 day' },
  { value: 2 * 86400, label: '2 days' },
  { value: 3 * 86400, label: '3 days' },
  { value: 7 * 86400, label: '7 days' },
  { value: 14 * 86400, label: '14 days' },
  { value: 30 * 86400, label: '30 days' },
];

/** "about 3 hours" for a gap in seconds. */
export function gapText(seconds: number | null | undefined): string | null {
  if (seconds == null || !Number.isFinite(seconds) || seconds <= 0) return null;
  if (seconds < 3600) return `about ${Math.max(1, Math.round(seconds / 60))} min`;
  if (seconds < 2 * 86400) {
    const h = Math.round(seconds / 3600);
    return `about ${h} hour${h === 1 ? '' : 's'}`;
  }
  return `about ${Math.round(seconds / 86400)} days`;
}

export function quietAfterLabel(value: number | null | undefined): string {
  const v = value ?? 0;
  return (
    QUIET_AFTER_CHOICES.find((c) => c.value === v)?.label ??
    gapText(v)?.replace('about ', '') ??
    'Auto'
  );
}

/** Per-favorite quiet alert: how long without a word before the watch calls it quiet. */
export function QuietAfterSetting({
  publicKey,
  meta,
  usualGapS,
  disabled,
  onSaved,
}: {
  publicKey: string;
  meta: NodeMeta | null;
  usualGapS: number | null | undefined;
  disabled?: boolean;
  onSaved: (meta: NodeMeta) => void;
}) {
  const [state, setState] = useState<'idle' | 'saving' | 'error'>('idle');
  const current = meta?.quiet_after ?? 0;
  const choices = QUIET_AFTER_CHOICES.some((c) => c.value === current)
    ? QUIET_AFTER_CHOICES
    : [...QUIET_AFTER_CHOICES, { value: current, label: quietAfterLabel(current) }];
  const gap = gapText(usualGapS);
  const save = async (value: number) => {
    setState('saving');
    try {
      onSaved(await othexApi.saveNodeMeta(publicKey, { quiet_after: value }));
      setState('idle');
    } catch {
      setState('error');
    }
  };
  return (
    <div className="space-y-2" data-testid="othex-quiet-after">
      <label className="flex min-h-11 flex-wrap items-center justify-between gap-2 text-sm">
        <span className="text-muted-foreground">Call it quiet after</span>
        <select
          value={current}
          disabled={disabled || state === 'saving'}
          onChange={(e) => save(Number(e.target.value))}
          className="h-11 min-w-32 rounded-full bg-surface-2 px-3 text-sm text-foreground disabled:opacity-50"
        >
          {choices.map((c) => (
            <option key={c.value} value={c.value}>
              {c.label}
            </option>
          ))}
        </select>
      </label>
      <p
        className={cn('text-xs', state === 'error' ? 'text-warning' : 'text-muted-foreground')}
        role="status"
      >
        {state === 'error'
          ? 'Could not save. Try again.'
          : state === 'saving'
            ? 'Saving'
            : meta?.quiet_since
              ? `Quiet since ${timeAgo(meta.quiet_since)}.`
              : current === 0
                ? `Auto follows how often it is usually heard${gap ? ` (${gap})` : ''}.`
                : `Marked quiet after ${quietAfterLabel(current)} without a word.`}
      </p>
    </div>
  );
}
