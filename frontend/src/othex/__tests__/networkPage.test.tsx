import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

const mocks = vi.hoisted(() => ({
  shell: null as unknown,
  getStatistics: vi.fn(),
  graph: vi.fn(),
}));

vi.mock('../nav', () => ({
  useOthexShellContext: () => mocks.shell,
  openNodePage: vi.fn(),
}));
vi.mock('../../api', () => ({ api: { getStatistics: mocks.getStatistics } }));
vi.mock('../networkApi', async (importOriginal) => {
  const real = await importOriginal<typeof import('../networkApi')>();
  return { ...real, othexApi: { ...real.othexApi, graph: mocks.graph } };
});
vi.mock('../../components/settings/SettingsStatisticsSection', () => ({
  SettingsStatisticsSection: () => <p>Full statistics</p>,
}));

import NetworkPage, { airtime, batteryPercent, Section } from '../pages/NetworkPage';

const NOW = Math.floor(Date.now() / 1000);

afterEach(() => {
  vi.clearAllMocks();
  window.localStorage.clear();
});

describe('NetworkPage', () => {
  it('keeps the plain Section export for other pages', () => {
    render(
      <Section title="Radio" hint="Settings">
        <p>body</p>
      </Section>
    );
    expect(screen.getByRole('region', { name: 'Radio' })).toBeInTheDocument();
  });

  it('labels estimates and airtime in seconds', () => {
    expect(batteryPercent(4200)).toBe(100);
    expect(batteryPercent(3750)).toBe(50);
    expect(batteryPercent(null)).toBeNull();
    expect(airtime(90, 3600)).toBe('90 s (2.5%)');
    expect(airtime(null, 3600)).toBe('—');
  });

  it('leads with tiles and opens one section at a time; graph loads only when open', async () => {
    mocks.shell = {
      statusProps: {
        config: { name: 'Base Camp' },
        health: {
          radio_connected: true,
          radio_stats: {
            timestamp: NOW - 30,
            battery_mv: 4010,
            uptime_secs: 7200,
            queue_len: 1,
            errors: 0,
            noise_floor: -112,
            last_rssi: -90,
            last_snr: 6.5,
            tx_air_secs: 36,
            rx_air_secs: 700,
            packets_recv: 420,
            packets_sent: 12,
            flood_tx: 4,
            direct_tx: 8,
            flood_rx: 300,
            direct_rx: 120,
          },
        },
      },
    };
    mocks.getStatistics.mockResolvedValue({
      packets_per_hour_72h: [{ timestamp: Math.floor(NOW / 3600) * 3600, count: 17 }],
      noise_floor_24h: {
        sample_interval_seconds: 300,
        coverage_seconds: 3600,
        latest_noise_floor_dbm: -112,
        latest_timestamp: NOW,
        samples: [
          { timestamp: NOW - 3600, noise_floor_dbm: -114 },
          { timestamp: NOW, noise_floor_dbm: -112 },
        ],
      },
    });
    mocks.graph.mockResolvedValue({
      days: 7,
      nodes: [],
      edges: [],
      messages_read: 10,
      message_limit: 10,
    });
    render(<NetworkPage />);
    const lead = screen.getByTestId('othex-network-lead');
    expect(lead).toHaveTextContent('4.01 V');
    expect(lead).toHaveTextContent('6.5 dB');
    expect(lead).toHaveTextContent('noise -112 dBm');
    await waitFor(() => expect(lead).toHaveTextContent('17/h'));
    expect(mocks.graph).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: /Traffic/ }));
    expect(await screen.findByText('36 s (0.5%)')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /Who hears whom/ }));
    await waitFor(() => expect(mocks.graph).toHaveBeenCalled());
    expect(screen.queryByText('36 s (0.5%)')).not.toBeInTheDocument();
    expect(await screen.findByText(/Counts are estimates/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /Diagnostics/ }));
    expect(await screen.findByText('Full statistics')).toBeInTheDocument();
  });
});
