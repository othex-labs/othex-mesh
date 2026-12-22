import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { perMinute, rateText, recentHopsMedian, type NetworkDelivery } from '../stats/api';
import { DeliveryPanel, deliveryDays, deliverySummary } from '../stats/NetworkStats';

const BASE: NetworkDelivery = {
  days: 7,
  sent: 4,
  acked: 3,
  pending: 0,
  rate: 0.75,
  rtt_p50_ms: null,
  attempts_avg: null,
  by_hops: [],
  daily: [
    { day: '2026-12-15', sent: 2, acked: 1, rate: 0.5 },
    { day: '2026-12-18', sent: 2, acked: 2, rate: 1 },
  ],
};

describe('network delivery stats', () => {
  it('sums up delivery, or says none were sent', () => {
    expect(deliverySummary(null)).toBe('How many direct messages were confirmed');
    expect(deliverySummary(BASE)).toBe('75% delivered · 3 of 4 confirmed · 7 days');
    expect(deliverySummary({ ...BASE, sent: 0, acked: 0, rate: null, daily: [] })).toBe(
      'No direct messages sent in 7 days'
    );
  });

  it('fills quiet days so they read apart from 0%', () => {
    const days = deliveryDays(BASE, 7, new Date(2026, 11, 20, 9));
    expect(days.map((d) => d.day)).toEqual([
      '2026-12-14',
      '2026-12-15',
      '2026-12-16',
      '2026-12-17',
      '2026-12-18',
      '2026-12-19',
      '2026-12-20',
    ]);
    expect(days[1].rate).toBe(0.5);
    expect(days[2].rate).toBeNull();
    render(<DeliveryPanel data={BASE} today={new Date(2026, 11, 20, 9)} />);
    const chart = screen.getByTestId('othex-delivery-daily');
    expect(chart.querySelectorAll('[data-missing]')).toHaveLength(5);
    expect(screen.queryByRole('table')).toBeNull();
  });

  it("keeps the server's newest day when its clock is a day ahead of the browser", () => {
    const ahead: NetworkDelivery = {
      ...BASE,
      daily: [...BASE.daily, { day: '2026-12-21', sent: 1, acked: 1, rate: 1 }],
    };
    // 23:30 on the 20th here is already the 21st on the server.
    const days = deliveryDays(ahead, 7, new Date(2026, 11, 20, 23, 30));
    expect(days.map((d) => d.day)).toEqual([
      '2026-12-15',
      '2026-12-16',
      '2026-12-17',
      '2026-12-18',
      '2026-12-19',
      '2026-12-20',
      '2026-12-21',
    ]);
    expect(days[6]).toMatchObject({ sent: 1, rate: 1 });
    // Across a month end too.
    const newYear = deliveryDays(
      { ...BASE, daily: [{ day: '2027-01-01', sent: 2, acked: 1, rate: 0.5 }] },
      3,
      new Date(2026, 11, 31, 23, 30)
    );
    expect(newYear.map((d) => d.day)).toEqual(['2026-12-30', '2026-12-31', '2027-01-01']);
  });

  it('counts packets per minute over the last hour and this one', () => {
    const now = 1_800_000_000 + 30 * 60; // half past the hour
    const hour = Math.floor(now / 3600) * 3600;
    expect(perMinute(null, now)).toBeNull();
    expect(
      perMinute(
        [
          { hour: hour - 3600, total: 60 },
          { hour, total: 30 },
        ],
        now
      )
    ).toBeCloseTo(1);
    expect(rateText(0.04)).toBe('0.0');
    expect(rateText(2.46)).toBe('2.5');
    expect(rateText(12.4)).toBe('12');
    expect(rateText(null)).toBe('—');
  });

  it('takes the median hops over the same last hour, the way the server does', () => {
    const now = 1_800_000_000 + 30 * 60;
    const hour = Math.floor(now / 3600) * 3600;
    const hops = (buckets: { hour: number; hops: Record<string, number> }[]) => ({
      hours: 72,
      start: hour - 72 * 3600,
      buckets: buckets.map((b) => ({ ...b, total: 0, p50: null })),
      total: 0,
      hops: {},
      p50: 9,
    });
    // Expected values are Python's statistics.median over every packet's hop count.
    expect(recentHopsMedian(null, now)).toBeNull();
    expect(recentHopsMedian(hops([{ hour: hour - 7200, hops: { '4': 9 } }]), now)).toBeNull();
    expect(
      recentHopsMedian(
        hops([
          { hour: hour - 7200, hops: { '4': 9 } },
          { hour: hour - 3600, hops: { '1': 2 } },
          { hour, hops: { '0': 1 } },
        ]),
        now
      )
    ).toBe(1);
    expect(recentHopsMedian(hops([{ hour, hops: { '1': 1, '3': 1 } }]), now)).toBe(2);
    expect(
      recentHopsMedian(
        hops([
          { hour: hour - 3600, hops: { '5': 2 } },
          { hour, hops: { '2': 2, '7': 0 } },
        ]),
        now
      )
    ).toBe(3.5);
  });
});
