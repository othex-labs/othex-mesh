import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';

const mocks = vi.hoisted(() => ({
  shell: null as unknown,
  getStatistics: vi.fn(),
  graph: vi.fn(),
  hops: vi.fn(),
  delivery: vi.fn(),
  navigateOthex: vi.fn(),
  openOthexPage: vi.fn(),
  openNodePage: vi.fn(),
}));

vi.mock('../nav', () => ({
  useOthexShellContext: () => mocks.shell,
  navigateOthex: mocks.navigateOthex,
  openMapFocus: vi.fn(),
}));
vi.mock('../navStore', async (importOriginal) => {
  const real = await importOriginal<typeof import('../navStore')>();
  return { ...real, openOthexPage: mocks.openOthexPage, openNodePage: mocks.openNodePage };
});
vi.mock('../stats/api', async (importOriginal) => {
  const real = await importOriginal<typeof import('../stats/api')>();
  return {
    ...real,
    statsApi: { ...real.statsApi, hops: mocks.hops, delivery: mocks.delivery },
  };
});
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

beforeEach(() => {
  mocks.hops.mockRejectedValue(new Error('offline'));
  mocks.delivery.mockRejectedValue(new Error('offline'));
});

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

  it('adds Packets/min and Nodes known tiles that open their pages', async () => {
    mocks.shell = { statusProps: { config: { name: 'Base Camp' }, health: null } };
    const hour = Math.floor(NOW / 3600) * 3600;
    mocks.getStatistics.mockResolvedValue({
      ...STATISTICS,
      packets_per_hour_72h: [
        { timestamp: hour - 3600, count: 120 },
        { timestamp: hour, count: 30 },
      ],
    });
    mocks.hops.mockResolvedValue(HOPS);
    render(<NetworkPage />);
    const lead = screen.getByTestId('othex-network-lead');
    const rate = await within(lead).findByRole('button', { name: /Packets\/min/ });
    await waitFor(() => expect(rate).toHaveTextContent('median 2 hops'));
    fireEvent.click(rate);
    expect(mocks.navigateOthex).toHaveBeenCalledWith('packets');
    const known = within(lead).getByRole('button', { name: /Nodes known/ });
    // 42 companions and rooms plus 5 repeaters: the same nodes the Nodes list shows.
    expect(known).toHaveTextContent('47');
    expect(known).toHaveTextContent('7 heard in 24h · 5 repeaters');
    fireEvent.click(known);
    expect(mocks.openOthexPage).toHaveBeenCalledWith({ page: 'nodes' });
    expect(within(lead).getAllByTestId('othex-stat-value')).toHaveLength(6);
  });

  it('gives the median hops of the last hour, not of the 72 h window', async () => {
    mocks.shell = { statusProps: { config: { name: 'Base Camp' }, health: null } };
    const hour = Math.floor(NOW / 3600) * 3600;
    mocks.getStatistics.mockResolvedValue(STATISTICS);
    mocks.hops.mockResolvedValue({
      ...HOPS,
      buckets: [
        { hour: hour - 5 * 3600, total: 9, hops: { '4': 9 }, p50: 4 },
        { hour: hour - 3600, total: 2, hops: { '1': 2 }, p50: 1 },
        { hour, total: 1, hops: { '0': 1 }, p50: 0 },
      ],
      hops: { '0': 1, '1': 2, '4': 9 },
      p50: 4,
    });
    render(<NetworkPage />);
    const rate = await within(screen.getByTestId('othex-network-lead')).findByRole('button', {
      name: /Packets\/min/,
    });
    await waitFor(() => expect(rate).toHaveTextContent(/^.*since \d{1,2}\s?[AP]M · median 1 hop/));
  });

  it('says nothing about hops when none arrived in the last hour', async () => {
    mocks.shell = { statusProps: { config: { name: 'Base Camp' }, health: null } };
    const hour = Math.floor(NOW / 3600) * 3600;
    mocks.getStatistics.mockResolvedValue(STATISTICS);
    mocks.hops.mockResolvedValue({
      ...HOPS,
      buckets: [{ hour: hour - 5 * 3600, total: 9, hops: { '2': 9 }, p50: 2 }],
    });
    render(<NetworkPage />);
    const rate = await within(screen.getByTestId('othex-network-lead')).findByRole('button', {
      name: /Packets\/min/,
    });
    await waitFor(() => expect(rate).toHaveTextContent(/since \d{1,2}\s?[AP]M · open Packets/));
    expect(rate).not.toHaveTextContent('median');
  });

  it('keeps tile hints short and moves browser sample counts to Diagnostics', async () => {
    mocks.shell = {
      statusProps: {
        health: { radio_connected: true, radio_stats: { timestamp: NOW - 5, queue_len: 0 } },
      },
    };
    mocks.getStatistics.mockResolvedValue(STATISTICS);
    render(<NetworkPage />);
    const lead = screen.getByTestId('othex-network-lead');
    const hints = within(lead).getAllByTestId('othex-stat-hint');
    for (const h of hints) expect(h.textContent).not.toMatch(/seen here/);
    expect(lead).toHaveTextContent('reading just now');
    await waitFor(() => expect(lead).toHaveTextContent('this hour · 24h trend'));
  });

  it('shows Hops by hour in Traffic with a link to packets', async () => {
    mocks.shell = { statusProps: { health: null } };
    mocks.getStatistics.mockResolvedValue(STATISTICS);
    mocks.hops.mockResolvedValue(HOPS);
    render(<NetworkPage />);
    fireEvent.click(screen.getByRole('button', { name: /Traffic/ }));
    expect(await screen.findByTestId('othex-hops-by-hour')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Open packets' }));
    expect(mocks.navigateOthex).toHaveBeenCalledWith('packets');
  });

  it('adds a DM delivery section between Traffic and Who hears whom', async () => {
    mocks.shell = { statusProps: { health: null } };
    mocks.getStatistics.mockResolvedValue(STATISTICS);
    mocks.delivery.mockResolvedValue({
      days: 30,
      sent: 25,
      acked: 23,
      pending: 1,
      rate: 0.92,
      rtt_p50_ms: 2400,
      attempts_avg: 1.3,
      by_hops: [
        { hops: 0, sent: 10, acked: 10, pending: 0, rate: 1, rtt_p50_ms: 900, attempts_avg: 1 },
        {
          hops: 2,
          sent: 15,
          acked: 13,
          pending: 1,
          rate: 0.867,
          rtt_p50_ms: 3100,
          attempts_avg: 1.5,
        },
      ],
      daily: [],
    });
    render(<NetworkPage />);
    const titles = screen
      .getAllByRole('button', { expanded: false })
      .map((b) => b.textContent ?? '')
      .filter((t) => /^(Traffic|DM delivery|Who hears whom)/.test(t));
    expect(titles.map((t) => t.split(/\d|Packets|How|Links|No /)[0].trim())).toEqual([
      'Traffic',
      'DM delivery',
      'Who hears whom',
    ]);
    const section = await screen.findByRole('button', { name: /DM delivery/ });
    await waitFor(() =>
      expect(section).toHaveTextContent('92% delivered · 23 of 25 confirmed · 1 waiting · 30 days')
    );
    fireEvent.click(section);
    const panel = await screen.findByTestId('othex-delivery');
    expect(within(panel).getByText('Unconfirmed').closest('div')).toHaveTextContent('2');
    expect(within(panel).getByRole('table')).toHaveTextContent('2 hops');
    expect(within(panel).getByRole('table')).toHaveTextContent('13 of 15');
    expect(panel).toHaveTextContent('Median reply 2.4 s · 1.3 tries per message');
  });

  it('opens the radio controls from the header', () => {
    mocks.shell = { statusProps: { health: null } };
    mocks.getStatistics.mockResolvedValue(STATISTICS);
    render(<NetworkPage />);
    fireEvent.click(screen.getByRole('button', { name: 'Radio controls' }));
    expect(mocks.openOthexPage).toHaveBeenCalledWith({ page: 'radio' });
  });
});

const STATISTICS = {
  contact_count: 42,
  repeater_count: 5,
  contacts_heard: { last_hour: 2, last_24_hours: 7, last_week: 20 },
  packets_per_hour_72h: [{ timestamp: Math.floor(NOW / 3600) * 3600, count: 17 }],
  noise_floor_24h: {
    sample_interval_seconds: 300,
    coverage_seconds: 0,
    latest_noise_floor_dbm: null,
    latest_timestamp: null,
    samples: [],
  },
};

const HOPS = {
  hours: 72,
  start: Math.floor(NOW / 3600) * 3600 - 72 * 3600,
  buckets: [{ hour: Math.floor(NOW / 3600) * 3600, total: 12, hops: { '0': 2, '2': 10 }, p50: 2 }],
  total: 12,
  hops: { '0': 2, '2': 10 },
  p50: 2,
};
