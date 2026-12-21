import { lazy, Suspense, useState, type ReactNode } from 'react';

import type { RadioStatsSnapshot, StatisticsResponse } from '../../types';
import { api } from '../../api';
import { useOthexShellContext, openNodePage } from '../nav';
import { othexApi, useOthexData } from '../networkApi';
import { fmt, formatDuration, QUALITY_COLORS, snrQuality, timeAgo } from '../format';
import { HearsGraph } from '../HearsGraph';
import { series, useHealthRing, type HealthReading } from '../healthRing';
import { fillHours, NoiseFloorChart, PacketsPerHourChart, hourSummary } from '../TrafficCharts';
import { cn } from '@/lib/utils';
import {
  Banner,
  PageHeader,
  PageSkeleton,
  Section as KitSection,
  SectionGroup,
  Sparkline,
  StatTile,
  type Tone,
} from '../ui';

const SettingsStatisticsSection = lazy(() =>
  import('../../components/settings/SettingsStatisticsSection').then((m) => ({
    default: m.SettingsStatisticsSection,
  }))
);

const WINDOWS = [
  { days: 1, label: '24 hours' },
  { days: 7, label: '7 days' },
  { days: 30, label: '30 days' },
];

/** 1.0 plain section heading; still used by other pages. */
export function Section({
  title,
  hint,
  children,
}: {
  title: string;
  hint?: string;
  children: ReactNode;
}) {
  return (
    <section className="space-y-3" aria-label={title}>
      <div>
        <h2 className="text-base font-normal text-foreground">{title}</h2>
        {hint && <p className="text-sm text-muted-foreground">{hint}</p>}
      </div>
      {children}
    </section>
  );
}

/** LiPo estimate, only for a rough sense of charge. */
export function batteryPercent(mv: number | null | undefined): number | null {
  if (mv == null || mv <= 0) return null;
  return Math.round(Math.min(100, Math.max(0, ((mv - 3300) / (4200 - 3300)) * 100)));
}

/** Airtime in seconds, with the share of uptime when known. */
export function airtime(
  secs: number | null | undefined,
  uptime: number | null | undefined
): string {
  if (secs == null) return '—';
  const s = `${Math.round(secs).toLocaleString()} s`;
  return uptime ? `${s} (${((secs / uptime) * 100).toFixed(1)}%)` : s;
}

function ringHint(ring: HealthReading[], stats: RadioStatsSnapshot | null | undefined): string {
  const fresh = stats?.timestamp ? `reading ${timeAgo(stats.timestamp)}` : 'no reading yet';
  if (ring.length < 2) return fresh;
  const since = new Date(ring[0].t * 1000).toLocaleTimeString([], {
    hour: 'numeric',
    minute: '2-digit',
  });
  return `${fresh} · ${ring.length} seen here since ${since}`;
}

const SNR_TONE: Record<string, Tone> = { good: 'ok', fair: 'warn', poor: 'off', unknown: 'info' };

function Tile({ label, value, sub }: { label: string; value: string; sub?: string }) {
  return <StatTile label={label} value={value} hint={sub} />;
}

/** Every reading from the radio, as plain tiles (Diagnostics and other pages). */
export function RadioHealthTiles({ stats }: { stats: RadioStatsSnapshot | null | undefined }) {
  if (!stats) {
    return (
      <p className="text-muted-foreground">
        Waiting for the first reading from the radio. Readings arrive about once a minute.
      </p>
    );
  }
  const uptime = stats.uptime_secs ?? null;
  const pct = batteryPercent(stats.battery_mv);
  return (
    <div
      className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-4"
      data-testid="othex-health"
    >
      <Tile
        label="Battery"
        value={stats.battery_mv != null ? `${(stats.battery_mv / 1000).toFixed(2)} V` : '—'}
        sub={pct != null ? `about ${pct}% (estimate)` : undefined}
      />
      <Tile label="Uptime" value={formatDuration(stats.uptime_secs)} />
      <Tile label="Send queue" value={fmt(stats.queue_len)} sub={`${fmt(stats.errors)} errors`} />
      <Tile label="Noise floor" value={fmt(stats.noise_floor, 'dBm')} />
      <Tile label="Last RSSI" value={fmt(stats.last_rssi, 'dBm')} />
      <Tile label="Last SNR" value={fmt(stats.last_snr, 'dB', 1)} />
      <Tile
        label="Packets received"
        value={fmt(stats.packets_recv)}
        sub={`${fmt(stats.flood_rx)} flood, ${fmt(stats.direct_rx)} direct`}
      />
      <Tile
        label="Packets sent"
        value={fmt(stats.packets_sent)}
        sub={`${fmt(stats.flood_tx)} flood, ${fmt(stats.direct_tx)} direct`}
      />
      <Tile label="Airtime sending" value={airtime(stats.tx_air_secs, uptime)} />
      <Tile label="Airtime listening" value={airtime(stats.rx_air_secs, uptime)} />
      <Tile label="Reading taken" value={stats.timestamp ? timeAgo(stats.timestamp) : '—'} />
    </div>
  );
}

/** Narrower trend lines on small screens so the value is not cut off. */
const LEAD_SPARK = 'w-12 sm:w-20';

function LeadTiles({
  stats,
  ring,
  statistics,
}: {
  stats: RadioStatsSnapshot | null | undefined;
  ring: HealthReading[];
  statistics: StatisticsResponse | null;
}) {
  const hint = ringHint(ring, stats);
  const battery = series(ring, 'battery_mv').map((v) => v / 1000);
  const queue = series(ring, 'queue_len');
  const snr = series(ring, 'last_snr');
  const noise = (statistics?.noise_floor_24h.samples ?? []).map((s) => s.noise_floor_dbm);
  const hours = statistics ? fillHours(statistics.packets_per_hour_72h, 24) : [];
  const { last } = hourSummary(hours);
  const pct = batteryPercent(stats?.battery_mv);
  const snrTone = SNR_TONE[snrQuality(stats?.last_snr ?? null)];
  const queueTone: Tone | undefined =
    stats?.queue_len == null ? undefined : stats.queue_len > 4 ? 'warn' : 'ok';
  return (
    <div className="grid grid-cols-2 gap-2 lg:grid-cols-4" data-testid="othex-network-lead">
      <StatTile
        label="Battery"
        value={stats?.battery_mv != null ? `${(stats.battery_mv / 1000).toFixed(2)} V` : '—'}
        tone={pct == null ? undefined : pct < 20 ? 'warn' : 'ok'}
        sparkline={
          battery.length > 1 ? (
            <Sparkline className={LEAD_SPARK} values={battery} label="Battery voltage trend" />
          ) : undefined
        }
        hint={pct != null ? `about ${pct}%` : hint}
      />
      <StatTile
        label="Signal / noise"
        value={stats ? fmt(stats.last_snr, 'dB', 1).replace(/unknown/g, '—') : '—'}
        tone={stats?.last_snr != null ? snrTone : undefined}
        sparkline={
          noise.length > 1 ? (
            <Sparkline
              className={LEAD_SPARK}
              values={noise}
              tone="warn"
              label="Noise floor, last 24 hours"
            />
          ) : snr.length > 1 ? (
            <Sparkline className={LEAD_SPARK} values={snr} tone={snrTone} label="Last SNR trend" />
          ) : undefined
        }
        hint={`noise ${stats ? fmt(stats.noise_floor, 'dBm').replace(/unknown/g, '—') : '—'} · ${noise.length > 1 ? '24 h' : hint}`}
      />
      <StatTile
        label="Send queue"
        value={stats?.queue_len != null ? String(stats.queue_len) : '—'}
        tone={queueTone}
        sparkline={
          queue.length > 1 ? (
            <Sparkline className={LEAD_SPARK} values={queue} label="Send queue trend" />
          ) : undefined
        }
        hint={hint}
      />
      <StatTile
        label="Traffic"
        value={last ? `${last.count.toLocaleString()}/h` : '—'}
        tone="info"
        sparkline={
          hours.length > 1 ? (
            <Sparkline
              className={LEAD_SPARK}
              values={hours.map((h) => h.count)}
              label="Packets per hour, last 24 hours"
            />
          ) : undefined
        }
        hint={statistics ? 'this hour · 24 h trend' : 'Loading'}
      />
    </div>
  );
}

export default function NetworkPage() {
  const shell = useOthexShellContext();
  const health = shell?.statusProps.health;
  const config = shell?.statusProps.config;
  const stats = health?.radio_stats;
  const ring = useHealthRing(stats);
  const [days, setDays] = useState(7);
  const [open, setOpen] = useState<string | null>(null);
  const statistics = useOthexData<StatisticsResponse>(() => api.getStatistics(), [], 60_000);
  // Graph only while its section is open (it is the heaviest read).
  const graph = useOthexData((signal) => othexApi.graph(days, signal), [days], 60_000, {
    key: String(days),
    paused: open !== 'graph',
  });

  const names = new Map((graph.data?.nodes ?? []).map((n) => [n.public_key, n.name]));
  const edges = graph.data?.edges ?? [];
  const topLinks = edges.slice(0, 12);
  const capped =
    graph.data?.messages_read != null &&
    graph.data.message_limit != null &&
    graph.data.messages_read >= graph.data.message_limit;
  const uptime = stats?.uptime_secs ?? null;

  const status = [
    config?.name,
    health?.radio_connected ? 'connected' : 'not connected',
    health?.radio_device_info?.model,
  ]
    .filter(Boolean)
    .join(' · ');

  return (
    <div className="mx-auto max-w-5xl space-y-4 p-4 md:p-6" data-testid="othex-network-page">
      <PageHeader title="Network" summary={status} />

      {!shell ? (
        <PageSkeleton rows={4} header={false} label="Loading radio readings" />
      ) : (
        <LeadTiles stats={stats} ring={ring} statistics={statistics.data} />
      )}
      {statistics.error && (
        <Banner tone="warn" action={{ label: 'Retry', onClick: statistics.retry }}>
          Traffic numbers did not load{statistics.data ? '; showing the last ones' : ''}.{' '}
          {statistics.error}
        </Banner>
      )}

      <SectionGroup openId={open} onOpenChange={setOpen}>
        <KitSection
          id="signal"
          title="Signal"
          summary={
            stats
              ? `SNR ${fmt(stats.last_snr, 'dB', 1)} · RSSI ${fmt(stats.last_rssi, 'dBm')} · noise ${fmt(stats.noise_floor, 'dBm')}`
              : 'Waiting for a reading'
          }
        >
          <div className="space-y-3">
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
              <Tile
                label="Last SNR"
                value={fmt(stats?.last_snr, 'dB', 1)}
                sub="last packet heard"
              />
              <Tile
                label="Last RSSI"
                value={fmt(stats?.last_rssi, 'dBm')}
                sub="last packet heard"
              />
              <Tile
                label="Noise floor"
                value={fmt(stats?.noise_floor, 'dBm')}
                sub="lower is quieter"
              />
            </div>
            {statistics.data ? (
              <NoiseFloorChart history={statistics.data.noise_floor_24h} />
            ) : (
              <PageSkeleton rows={1} header={false} label="Loading noise floor" />
            )}
            {series(ring, 'last_snr').length > 1 && (
              <p className="text-xs text-muted-foreground">
                SNR trend from {series(ring, 'last_snr').length} readings this browser has seen; the
                server keeps only the latest.
              </p>
            )}
          </div>
        </KitSection>

        <KitSection
          id="traffic"
          title="Traffic"
          summary={
            stats
              ? `${fmt(stats.packets_recv)} received · ${fmt(stats.packets_sent)} sent · ${airtime(stats.tx_air_secs, uptime)} sending`
              : 'Packets and airtime'
          }
        >
          <div className="space-y-3">
            {statistics.data ? (
              <PacketsPerHourChart buckets={statistics.data.packets_per_hour_72h} />
            ) : (
              <PageSkeleton rows={1} header={false} label="Loading traffic" />
            )}
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
              <Tile
                label="Received"
                value={fmt(stats?.packets_recv)}
                sub={`${fmt(stats?.flood_rx)} flood, ${fmt(stats?.direct_rx)} direct`}
              />
              <Tile
                label="Sent"
                value={fmt(stats?.packets_sent)}
                sub={`${fmt(stats?.flood_tx)} flood, ${fmt(stats?.direct_tx)} direct`}
              />
              <Tile
                label="Airtime sending"
                value={airtime(stats?.tx_air_secs, uptime)}
                sub="since the radio started"
              />
              <Tile
                label="Airtime listening"
                value={airtime(stats?.rx_air_secs, uptime)}
                sub="since the radio started"
              />
            </div>
            <p className="text-xs text-muted-foreground">
              Radio counters reset when the radio restarts; the hourly chart comes from packets
              stored on the server.
            </p>
          </div>
        </KitSection>

        <KitSection
          id="graph"
          title="Who hears whom"
          summary={
            graph.data
              ? `${graph.data.nodes.length} nodes · ${edges.length} links · ${WINDOWS.find((w) => w.days === days)?.label}`
              : 'Links from advert and message paths'
          }
        >
          <div className="space-y-3">
            <p className="text-sm text-muted-foreground">
              Built from advert and message paths. Only the last hop into this radio has a signal
              reading.
            </p>
            <div className="flex flex-wrap gap-2" role="group" aria-label="Time window">
              {WINDOWS.map((w) => (
                <button
                  key={w.days}
                  type="button"
                  aria-pressed={days === w.days}
                  onClick={() => setDays(w.days)}
                  className={cn(
                    'min-h-11 rounded-full px-4 text-sm',
                    days === w.days
                      ? 'bg-primary text-primary-foreground'
                      : 'bg-surface-2 text-muted-foreground hover:bg-surface-3'
                  )}
                >
                  {w.label}
                </button>
              ))}
            </div>
            {graph.error && (
              <Banner tone="warn" action={{ label: 'Retry', onClick: graph.retry }}>
                The graph did not load{graph.data ? '; showing the last one' : ''}. {graph.error}
              </Banner>
            )}
            {!graph.data && graph.loading && (
              <PageSkeleton rows={3} header={false} label="Loading graph" />
            )}
            {capped && (
              <p className="text-xs text-muted-foreground">
                Counts are estimates: only the newest {graph.data!.message_limit!.toLocaleString()}{' '}
                messages in this window were read.
              </p>
            )}
            {graph.data && <HearsGraph graph={graph.data} />}
            {topLinks.length > 0 && (
              <div className="space-y-1">
                <h3 className="text-sm font-normal text-foreground">Busiest links</h3>
                <ul className="space-y-0.5 text-sm text-muted-foreground">
                  {topLinks.map((e) => (
                    <li
                      key={`${e.source}-${e.target}`}
                      className="flex flex-wrap items-center gap-x-2"
                    >
                      <button
                        type="button"
                        className="min-h-11 text-primary underline-offset-2 hover:underline"
                        onClick={() => openNodePage(e.target)}
                      >
                        {names.get(e.target) ?? e.target.slice(0, 8)}
                      </button>
                      <span>heard</span>
                      <button
                        type="button"
                        className="min-h-11 text-primary underline-offset-2 hover:underline"
                        onClick={() => openNodePage(e.source)}
                      >
                        {names.get(e.source) ?? e.source.slice(0, 8)}
                      </button>
                      <span>{e.count}×</span>
                      {e.snr != null && (
                        <span style={{ color: QUALITY_COLORS[e.quality] }}>
                          SNR {e.snr.toFixed(1)} dB
                        </span>
                      )}
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        </KitSection>

        <KitSection
          id="diagnostics"
          title="Diagnostics"
          summary={
            stats
              ? `uptime ${formatDuration(stats.uptime_secs)} · ${fmt(stats.errors)} errors · reading ${stats.timestamp ? timeAgo(stats.timestamp) : '—'}`
              : 'Every reading and the full statistics'
          }
        >
          <div className="space-y-4">
            <RadioHealthTiles stats={stats} />
            <Suspense
              fallback={<PageSkeleton rows={3} header={false} label="Loading statistics" />}
            >
              <SettingsStatisticsSection />
            </Suspense>
          </div>
        </KitSection>
      </SectionGroup>
    </div>
  );
}
