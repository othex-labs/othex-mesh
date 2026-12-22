/**
 * Othex 1.2.0 mesh statistics: types and fetchers for the stats endpoints
 * (GET /api/othex/...). Every count comes from what this server heard; none of
 * these calls reach outside the mesh.
 */

const BASE = './api/othex';

async function request<T>(path: string, signal?: AbortSignal, init?: RequestInit): Promise<T> {
  const res = await fetch(`${BASE}${path}`, {
    ...init,
    headers: {
      Accept: 'application/json',
      ...(init?.body ? { 'Content-Type': 'application/json' } : {}),
    },
    signal,
  });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = (await res.json()) as { detail?: unknown };
      if (typeof body.detail === 'string') detail = body.detail;
    } catch {
      // keep statusText
    }
    throw new Error(detail || `HTTP ${res.status}`);
  }
  return (await res.json()) as T;
}

/** A full public key: 64 hex characters. Stats calls need one. */
export const FULL_KEY = /^[0-9a-f]{64}$/i;

export interface NumberSummary {
  n: number;
  median: number | null;
  min: number | null;
  max: number | null;
}

export interface DeliverySummary {
  sent: number;
  acked: number;
  pending: number;
  /** acked / (sent - pending), 0..1; null when nothing has settled. */
  rate: number | null;
  rtt_p50_ms: number | null;
  attempts_avg: number | null;
}

export interface NodeStatsDay {
  day: string;
  heard: number;
  packets: number;
  hops_p50: number | null;
  snr_p50: number | null;
  rssi_p50: number | null;
  carried: number;
  heard_by: number;
  route_changes: number;
}

export interface NamedCount {
  public_key: string;
  name: string | null;
  count: number;
}

export interface NodeStats {
  public_key: string;
  name: string | null;
  days: number;
  detail_days: number;
  today: {
    heard: number;
    packets: number;
    heard_by: number;
    carried: number;
    hops_median: number | null;
  };
  daily: NodeStatsDay[];
  hops: { median: number | null; best: number | null; worst: number | null; n: number };
  route_changes: number;
  repeaters: NamedCount[];
  heard_by: NamedCount[];
  snr: NumberSummary;
  rssi: NumberSummary;
  last_active: number | null;
  usual_gap_s: number | null;
  delivery: DeliverySummary;
}

export interface RouteRepeater {
  prefix: string;
  public_key: string | null;
  name: string | null;
}

export interface LikelyRouteEntry {
  path: string;
  hops: number;
  count: number;
  /** Null when nothing was counted (adverts heard 0 times): no percent then. */
  share: number | null;
  last_at: number | null;
  ambiguous: boolean;
  repeaters: RouteRepeater[];
}

export interface LikelyRoute {
  public_key: string;
  days: number;
  source: 'heard' | 'adverts' | 'none';
  heard: number;
  route: LikelyRouteEntry | null;
  alternatives: LikelyRouteEntry[];
}

export interface HopsBucket {
  hour: number;
  total: number;
  /** Packets by hop count, keyed "0", "1", ... */
  hops: Record<string, number>;
  p50: number | null;
}

export interface NetworkHops {
  hours: number;
  start: number;
  buckets: HopsBucket[];
  total: number;
  hops: Record<string, number>;
  p50: number | null;
}

export interface NetworkDelivery extends DeliverySummary {
  days: number;
  by_hops: (DeliverySummary & { hops: number | null })[];
  daily: { day: string; sent: number; acked: number; rate: number | null }[];
}

export interface RepeaterActivity {
  public_key: string;
  name: string | null;
  carried: number;
  last_hop: number | null;
  snr_trend: { day: string; snr: number | null }[];
  last_active: number | null;
  usual_gap_s: number | null;
  quiet_after_s: number | null;
  silent_for_s: number | null;
  quiet: boolean;
}

export interface RepeatersActivity {
  days: number;
  repeaters: RepeaterActivity[];
  quiet: number;
}

/** The capture queue's counters since the server started. */
export interface CaptureCounts {
  offered: number;
  written: number;
  dropped: number;
  failed: number;
  queued: number;
  capturing: boolean;
}

/** What one stats table holds (times are seconds, or YYYY-MM-DD for daily). */
export interface TableSpan {
  count: number;
  oldest: number | string | null;
  newest: number | string | null;
  keep_days: number;
  /** Raw records already past their keep window (pruned hourly). */
  past_keep?: number;
}

export interface Diagnostics {
  generated_at: number;
  capture: CaptureCounts;
  /** null before the stats tables exist. */
  tables: Record<string, TableSpan> | null;
  obs_keep_days: number;
  analyzer_lookups: boolean;
  contacts: { total: number; by_type: Record<string, number> };
  today: {
    heard: number;
    packets: number;
    hops_p50: number | null;
    snr_p50: number | null;
    top_carriers: { key: string; carried: number }[];
  };
}

export interface StatsSettings {
  obs_keep_days: number;
  obs_keep_min: number;
  obs_keep_max: number;
  daily_keep_days: number;
  dm_keep_days: number;
  capture: CaptureCounts;
}

const q = (key: string) => encodeURIComponent(key.toLowerCase());

export const statsApi = {
  node: (publicKey: string, days = 30, signal?: AbortSignal) =>
    request<NodeStats>(`/nodes/${q(publicKey)}/stats?days=${days}`, signal),
  likelyRoute: (publicKey: string, days = 7, signal?: AbortSignal) =>
    request<LikelyRoute>(`/nodes/${q(publicKey)}/likely-route?days=${days}`, signal),
  hops: (hours = 72, signal?: AbortSignal) =>
    request<NetworkHops>(`/network/hops?hours=${hours}`, signal),
  delivery: (days = 30, signal?: AbortSignal) =>
    request<NetworkDelivery>(`/network/delivery?days=${days}`, signal),
  repeaters: (days = 7, signal?: AbortSignal) =>
    request<RepeatersActivity>(`/repeaters/activity?days=${days}`, signal),
  diagnostics: (signal?: AbortSignal) => request<Diagnostics>('/diagnostics', signal),
  settings: (signal?: AbortSignal) => request<StatsSettings>('/stats/settings', signal),
  saveSettings: (obsKeepDays: number, signal?: AbortSignal) =>
    request<StatsSettings>('/stats/settings', signal, {
      method: 'PUT',
      body: JSON.stringify({ obs_keep_days: obsKeepDays }),
    }),
};

/** Delivery as "92%" or a dash when nothing settled. */
export function deliveryPercent(d: Pick<DeliverySummary, 'rate'> | null | undefined): string {
  return d?.rate == null ? '—' : `${Math.round(d.rate * 100)}%`;
}

/** Hops as "Direct", "1 hop", "3 hops"; a dash when unknown. */
export function hopCount(h: number | null | undefined): string {
  if (h == null || !Number.isFinite(h)) return '—';
  const r = Math.round(h * 10) / 10;
  if (r === 0) return 'Direct';
  return `${r} hop${r === 1 ? '' : 's'}`;
}

/**
 * Packets per minute from hourly buckets: the last full hour plus this one,
 * over the minutes they cover.
 */
export function perMinute(
  buckets: readonly { hour: number; total: number }[] | null | undefined,
  now = Date.now() / 1000
): number | null {
  if (!buckets) return null;
  const hourStart = Math.floor(now / 3600) * 3600;
  const prev = buckets.find((b) => b.hour === hourStart - 3600)?.total ?? 0;
  const cur = buckets.find((b) => b.hour === hourStart)?.total ?? 0;
  const minutes = 60 + Math.max(1, (now - hourStart) / 60);
  return (prev + cur) / minutes;
}

/**
 * Median hops of the flood packets in the same window as perMinute (the last full
 * hour and this one), the server's way (median of every packet's hop count).
 * Null when none arrived then: the 72 h median would not be "last hour".
 */
export function recentHopsMedian(
  h: NetworkHops | null | undefined,
  now = Date.now() / 1000
): number | null {
  if (!h) return null;
  const hourStart = Math.floor(now / 3600) * 3600;
  const counts = new Map<number, number>();
  for (const b of h.buckets) {
    if (b.hour !== hourStart && b.hour !== hourStart - 3600) continue;
    for (const [hops, n] of Object.entries(b.hops)) {
      counts.set(Number(hops), (counts.get(Number(hops)) ?? 0) + n);
    }
  }
  const sorted = [...counts.entries()].filter(([, n]) => n > 0).sort((a, b) => a[0] - b[0]);
  const total = sorted.reduce((sum, [, n]) => sum + n, 0);
  if (total === 0) return null;
  // The k-th smallest hop count (0-based), as in statistics.median on the server.
  const at = (k: number) => {
    let seen = 0;
    for (const [hops, n] of sorted) {
      seen += n;
      if (k < seen) return hops;
    }
    return sorted[sorted.length - 1][0];
  };
  return total % 2 ? at((total - 1) / 2) : (at(total / 2 - 1) + at(total / 2)) / 2;
}

/**
 * Where the perMinute / recentHopsMedian window starts (the last full hour), as a
 * local hour ("6 AM"): the window is 60 to 120 minutes long, so the tile says
 * "since 6 AM" rather than "last hour".
 */
export function recentWindowStart(now = Date.now() / 1000): string {
  const start = (Math.floor(now / 3600) - 1) * 3600;
  return new Date(start * 1000).toLocaleTimeString([], { hour: 'numeric' });
}

/** Flood packets per minute from network/hops. */
export function packetsPerMinute(h: NetworkHops | null | undefined, now = Date.now() / 1000) {
  return h ? perMinute(h.buckets, now) : null;
}

/** "2.4" or "0.3" or "12" per minute. */
export function rateText(v: number | null | undefined): string {
  if (v == null || !Number.isFinite(v)) return '—';
  if (v >= 10) return Math.round(v).toLocaleString();
  return (Math.round(v * 10) / 10).toFixed(1);
}
