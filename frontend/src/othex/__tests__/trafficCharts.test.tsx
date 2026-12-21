import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';

import { fillHours, hourSummary, NoiseFloorChart, PacketsPerHourChart } from '../TrafficCharts';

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
});
