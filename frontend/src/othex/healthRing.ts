import { useEffect, useState } from 'react';

import type { RadioStatsSnapshot } from '../types';

/**
 * Othex: the server keeps only the latest radio reading (plus 24 h of noise
 * floor), so battery, queue and signal trends come from the readings this
 * browser has seen. Kept per browser, newest last, and labelled that way.
 */

export interface HealthReading {
  t: number;
  battery_mv: number | null;
  queue_len: number | null;
  last_snr: number | null;
  noise_floor: number | null;
}

export const HEALTH_RING_KEY = 'othex-health-ring';
export const HEALTH_RING_MAX = 240;
/** Readings older than this are dropped (a stale trend is worse than none). */
export const HEALTH_RING_MAX_AGE = 3 * 86400;

const num = (v: unknown): number | null => (typeof v === 'number' && Number.isFinite(v) ? v : null);

/** Add one reading; ignores repeats of the same timestamp, keeps order and the cap. */
export function pushReading(
  ring: HealthReading[],
  stats: RadioStatsSnapshot | null | undefined,
  max = HEALTH_RING_MAX,
  now = Date.now() / 1000
): HealthReading[] {
  if (!stats || typeof stats.timestamp !== 'number') return ring;
  const t = stats.timestamp;
  const kept = ring.filter((r) => now - r.t <= HEALTH_RING_MAX_AGE);
  if (kept.some((r) => r.t === t)) return kept.length === ring.length ? ring : kept;
  const next = [
    ...kept,
    {
      t,
      battery_mv: num(stats.battery_mv),
      queue_len: num(stats.queue_len),
      last_snr: num(stats.last_snr),
      noise_floor: num(stats.noise_floor),
    },
  ].sort((a, b) => a.t - b.t);
  return next.length > max ? next.slice(next.length - max) : next;
}

export function loadRing(): HealthReading[] {
  try {
    const raw = window.localStorage.getItem(HEALTH_RING_KEY);
    const parsed: unknown = raw ? JSON.parse(raw) : [];
    if (!Array.isArray(parsed)) return [];
    return parsed.filter((r): r is HealthReading => r && typeof r.t === 'number');
  } catch {
    return [];
  }
}

function saveRing(ring: HealthReading[]) {
  try {
    window.localStorage.setItem(HEALTH_RING_KEY, JSON.stringify(ring));
  } catch {
    /* storage full or blocked: the trend just stays in memory */
  }
}

/** Values of one field, oldest first, blanks skipped. */
export function series(ring: HealthReading[], field: keyof Omit<HealthReading, 't'>): number[] {
  return ring.map((r) => r[field]).filter((v): v is number => v != null);
}

export function useHealthRing(stats: RadioStatsSnapshot | null | undefined): HealthReading[] {
  const [ring, setRing] = useState<HealthReading[]>(() => loadRing());
  const stamp = stats?.timestamp;
  useEffect(() => {
    if (stamp == null) return;
    setRing((prev) => {
      const next = pushReading(prev, stats);
      if (next !== prev) saveRing(next);
      return next;
    });
    // Only a new reading (timestamp) adds to the ring.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [stamp]);
  return ring;
}
