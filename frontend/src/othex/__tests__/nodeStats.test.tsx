import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import {
  gapText,
  HopTrend,
  likelyRouteChain,
  LikelyRouteView,
  nodeTodayLine,
  pathHistorySummary,
  QUIET_AFTER_CHOICES,
  quietAfterLabel,
} from '../stats/NodeStats';
import type { NodeStats } from '../stats/api';

function day(d: string, hops: number | null): NodeStats['daily'][number] {
  return {
    day: d,
    heard: 1,
    packets: 1,
    hops_p50: hops,
    snr_p50: null,
    rssi_p50: null,
    carried: 0,
    heard_by: 0,
    route_changes: 0,
  };
}

const stats = {
  today: { heard: 1, packets: 1, heard_by: 2, carried: 0, hops_median: 1 },
  hops: { median: 0, best: 0, worst: 0, n: 3 },
} as unknown as NodeStats;

describe('node stats helpers', () => {
  it('writes the today line with plain plurals', () => {
    expect(nodeTodayLine(null)).toBeNull();
    expect(nodeTodayLine(stats)).toBe('1 packet today · heard by 2');
  });

  it('summarizes path history, or says nothing is recorded', () => {
    expect(pathHistorySummary(stats, 1)).toBe('Median direct · 1 advert route');
    expect(pathHistorySummary(null, 0)).toBe('No routes recorded yet');
  });

  it('labels quiet-after choices and odd values', () => {
    expect(QUIET_AFTER_CHOICES[0]).toEqual({ value: 0, label: 'Auto' });
    expect(quietAfterLabel(null)).toBe('Auto');
    expect(quietAfterLabel(6 * 3600)).toBe('6 hours');
    expect(quietAfterLabel(5 * 86400)).toBe('5 days');
    expect(gapText(0)).toBeNull();
    expect(gapText(90)).toBe('about 2 min');
    expect(gapText(3600)).toBe('about 1 hour');
  });

  it('marks unknown repeaters as uncertain only when the route is ambiguous', () => {
    const route = {
      path: 'ab12',
      hops: 2,
      count: 3,
      share: 1,
      last_at: null,
      ambiguous: false,
      repeaters: [
        { prefix: 'ab', public_key: 'ab'.repeat(32), name: 'Ridge Relay' },
        { prefix: '12', public_key: null, name: null },
      ],
    };
    const node = { id: 'n', name: 'Fern Hollow' };
    const me = { id: 'm', name: 'This radio' };
    const chain = likelyRouteChain(route, node, me);
    expect(chain.map((c) => c.role)).toEqual(['start', 'hop', 'hop', 'end']);
    expect(chain[2]).toMatchObject({ unknown: true, ambiguous: false });
    const amb = likelyRouteChain({ ...route, ambiguous: true }, node, me);
    expect(amb[2]).toMatchObject({ unknown: false, ambiguous: true });
  });

  it('shows no percent when the server had nothing to share it from', () => {
    const entry = (share: number | null, hops: number) => ({
      path: '',
      hops,
      count: 0,
      share,
      last_at: null,
      ambiguous: false,
      repeaters: [],
    });
    const node = { id: 'n', name: 'Fern Hollow' };
    const me = { id: 'm', name: 'This radio' };
    const { unmount } = render(
      <LikelyRouteView
        route={{
          public_key: 'f1'.repeat(32),
          days: 7,
          source: 'adverts',
          heard: 0,
          route: entry(null, 0),
          alternatives: [entry(null, 1)],
        }}
        node={node}
        me={me}
        onOpenNode={() => {}}
      />
    );
    const view = screen.getByTestId('othex-likely-route');
    expect(view.textContent).not.toMatch(/%|NaN/);
    expect(view).toHaveTextContent('0 adverts on this path, all time');
    unmount();
    render(
      <LikelyRouteView
        route={{
          public_key: 'f1'.repeat(32),
          days: 7,
          source: 'heard',
          heard: 4,
          route: { ...entry(0.75, 0), count: 3 },
          alternatives: [{ ...entry(0.25, 1), count: 1 }],
        }}
        node={node}
        me={me}
        onOpenNode={() => {}}
      />
    );
    expect(screen.getByTestId('othex-likely-route')).toHaveTextContent('(75%)');
    expect(screen.getByTestId('othex-likely-route')).toHaveTextContent('(25%)');
  });

  it('draws a hop trend with stubs for silent days, or asks for more days', () => {
    const { unmount } = render(<HopTrend daily={[day('2026-12-20', 2)]} />);
    expect(screen.queryByTestId('othex-hop-trend')).toBeNull();
    expect(screen.getByText(/Not enough days/)).toBeInTheDocument();
    unmount();
    render(
      <HopTrend daily={[day('2026-12-18', 1), day('2026-12-19', null), day('2026-12-20', 3)]} />
    );
    const trend = screen.getByTestId('othex-hop-trend');
    expect(trend.querySelectorAll('[data-missing]')).toHaveLength(1);
    expect(screen.getByTestId('othex-time-axis')).toHaveTextContent('Today');
  });
});
