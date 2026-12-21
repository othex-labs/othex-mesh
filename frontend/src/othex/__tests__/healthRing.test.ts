import { describe, expect, it } from 'vitest';

import { HEALTH_RING_MAX_AGE, pushReading, series } from '../healthRing';
import type { RadioStatsSnapshot } from '../../types';

const NOW = 1_800_000_000;

function stats(t: number, over: Partial<RadioStatsSnapshot> = {}): RadioStatsSnapshot {
  return {
    timestamp: t,
    battery_mv: 4000,
    queue_len: 0,
    last_snr: 5,
    noise_floor: -110,
    ...over,
  } as RadioStatsSnapshot;
}

describe('healthRing', () => {
  it('adds readings once, in time order, and caps the length', () => {
    let ring = pushReading([], stats(NOW - 120), 3, NOW);
    ring = pushReading(ring, stats(NOW - 120), 3, NOW);
    expect(ring).toHaveLength(1);
    ring = pushReading(ring, stats(NOW - 180), 3, NOW);
    ring = pushReading(ring, stats(NOW - 60), 3, NOW);
    ring = pushReading(ring, stats(NOW), 3, NOW);
    expect(ring.map((r) => r.t)).toEqual([NOW - 120, NOW - 60, NOW]);
  });

  it('drops old readings and ignores empty snapshots', () => {
    const old = pushReading(
      [],
      stats(NOW - HEALTH_RING_MAX_AGE - 5),
      10,
      NOW - HEALTH_RING_MAX_AGE
    );
    expect(pushReading(old, stats(NOW), 10, NOW).map((r) => r.t)).toEqual([NOW]);
    expect(pushReading(old, null, 10, NOW)).toBe(old);
  });

  it('series skips missing values', () => {
    let ring = pushReading([], stats(NOW - 60, { battery_mv: 3900 }), 10, NOW);
    ring = pushReading(ring, stats(NOW, { battery_mv: null }), 10, NOW);
    expect(series(ring, 'battery_mv')).toEqual([3900]);
    expect(series(ring, 'last_snr')).toEqual([5, 5]);
  });
});
