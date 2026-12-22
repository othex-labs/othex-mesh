import { describe, expect, it } from 'vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';

import {
  fillHours,
  hopHours,
  HopsByHourChart,
  hourSummary,
  NoiseFloorChart,
  PacketsPerHourChart,
  timeAnchors,
} from '../TrafficCharts';
import type { NetworkHops } from '../stats/api';

const NOW = 1_800_000_000;
const HOUR = Math.floor(NOW / 3600) * 3600;

describe('TrafficCharts', () => {
  it('fills quiet hours with zero, newest last', () => {
    const filled = fillHours(
      [
        { timestamp: HOUR - 7200, count: 5 },
        { timestamp: HOUR, count: 2 },
      ],
      4,
      NOW
    );
    expect(filled.map((b) => b.count)).toEqual([0, 5, 0, 2]);
    expect(filled[3].timestamp).toBe(HOUR);
    expect(hourSummary(filled)).toMatchObject({ total: 7, peak: { count: 5 }, last: { count: 2 } });
  });

  it('draws packets per hour with a plain caption', () => {
    render(
      <PacketsPerHourChart
        buckets={[
          { timestamp: HOUR - 3600, count: 40 },
          { timestamp: HOUR, count: 9 },
        ]}
        now={NOW}
      />
    );
    expect(screen.getByRole('img', { name: /72 hours: 49 in total, peak 40/ })).toBeInTheDocument();
    expect(screen.getByText(/this hour 9/)).toBeInTheDocument();
  });

  it('keeps the leading partial hour of the rolling 72 hours', () => {
    const now = HOUR + 1800;
    const first = Math.floor((now - 72 * 3600) / 3600) * 3600;
    render(
      <PacketsPerHourChart
        buckets={[
          { timestamp: first, count: 30 },
          { timestamp: HOUR, count: 2 },
        ]}
        now={now}
      />
    );
    expect(screen.getByRole('img', { name: /72 hours: 32 in total, peak 30/ })).toBeInTheDocument();
  });

  it('says so when there is nothing to draw', () => {
    render(<PacketsPerHourChart buckets={[]} now={NOW} />);
    expect(screen.getByText('No packets in the last 72 hours.')).toBeInTheDocument();
    render(
      <NoiseFloorChart
        history={{
          sample_interval_seconds: 60,
          coverage_seconds: 60,
          latest_noise_floor_dbm: -110,
          latest_timestamp: NOW,
          samples: [{ timestamp: NOW, noise_floor_dbm: -110 }],
        }}
      />
    );
    expect(
      screen.getByText(/Not enough noise floor readings yet \(one so far\)/)
    ).toBeInTheDocument();
  });

  it('draws the noise floor range', () => {
    render(
      <NoiseFloorChart
        history={{
          sample_interval_seconds: 300,
          coverage_seconds: 7200,
          latest_noise_floor_dbm: -108,
          latest_timestamp: NOW,
          samples: [
            { timestamp: NOW - 7200, noise_floor_dbm: -115 },
            { timestamp: NOW - 3600, noise_floor_dbm: -112 },
            { timestamp: NOW, noise_floor_dbm: -108 },
          ],
        }}
      />
    );
    expect(
      screen.getByRole('img', { name: 'Noise floor between -115 and -108 dBm over 2 hours.' })
    ).toBeInTheDocument();
  });

  it('puts three to five time anchors under a chart, latest on the right', () => {
    expect(timeAnchors(0, 300, 4)).toEqual([0, 100, 200, 300]);
    expect(timeAnchors(0, 100, 9)).toHaveLength(5);
    expect(timeAnchors(0, 100, 1)).toHaveLength(3);
    render(<PacketsPerHourChart buckets={[{ timestamp: HOUR, count: 9 }]} now={NOW} />);
    const axis = screen.getByTestId('othex-time-axis');
    expect(axis.children).toHaveLength(4);
    expect(axis.lastElementChild).toHaveTextContent('Now');
  });

  it('reads one hour out on focus and arrow keys', () => {
    render(
      <PacketsPerHourChart
        buckets={[
          { timestamp: HOUR - 3600, count: 40 },
          { timestamp: HOUR, count: 9 },
        ]}
        now={NOW}
      />
    );
    const body = screen.getByRole('group', { name: /Packets per hour/ });
    expect(screen.getByText(/Touch or hover the chart/)).toBeInTheDocument();
    fireEvent.focus(body);
    expect(screen.getByText(/· 9 packets$/)).toBeInTheDocument();
    fireEvent.keyDown(body, { key: 'ArrowLeft' });
    expect(screen.getByText(/· 40 packets$/)).toBeInTheDocument();
    fireEvent.keyDown(body, { key: 'Escape' });
    expect(screen.getByText(/Touch or hover the chart/)).toBeInTheDocument();
  });

  it('stacks hops by hour and keeps quiet hours apart from direct ones', () => {
    const data: NetworkHops = {
      hours: 72,
      start: HOUR - 72 * 3600,
      buckets: [
        { hour: HOUR - 7200, total: 6, hops: { '0': 4, '2': 1, '5': 1 }, p50: 0 },
        { hour: HOUR, total: 3, hops: { '1': 3 }, p50: 1 },
      ],
      total: 9,
      hops: { '0': 4, '1': 3, '2': 1, '5': 1 },
      p50: 0.5,
    };
    const rows = hopHours(data, 4, NOW);
    expect(rows.map((r) => r.groups)).toEqual([null, [4, 0, 1, 1], null, [0, 3, 0, 0]]);
    const { container } = render(<HopsByHourChart data={data} now={NOW} />);
    expect(screen.getByRole('img', { name: /9 relayed packets/ })).toBeInTheDocument();
    expect(container.querySelectorAll('[data-missing="true"]')).toHaveLength(71);
    const legend = screen.getByRole('list', { name: 'Hop colors' });
    expect(within(legend).getByText('Direct')).toBeInTheDocument();
    const body = screen.getByRole('group', { name: /Hops by hour/ });
    fireEvent.focus(body);
    expect(screen.getByText(/median 1 hop · 1 hop 3$/)).toBeInTheDocument();
    fireEvent.keyDown(body, { key: 'ArrowLeft' });
    expect(screen.getByText(/· nothing heard$/)).toBeInTheDocument();
  });

  it('says so when no relayed packets were heard', () => {
    render(
      <HopsByHourChart
        data={{ hours: 72, start: HOUR, buckets: [], total: 0, hops: {}, p50: null }}
        now={NOW}
      />
    );
    expect(screen.getByText('No relayed packets in the last 72 hours.')).toBeInTheDocument();
  });
});
