import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({ getStatistics: vi.fn() }));

vi.mock('../../api', () => ({ api: { getStatistics: mocks.getStatistics } }));
vi.mock('../stats/StatsSettings', () => ({
  KeepRawRecords: () => <p>keep stub</p>,
  DiagnosticsView: () => <p>diagnostics stub</p>,
}));

import { SettingsStatisticsSection } from '../../components/settings/SettingsStatisticsSection';

const COUNTS = { last_hour: 1, last_24_hours: 2, last_week: 3 };

describe('Settings > Statistics', () => {
  it('has no dividers or bold, spans the third tile on phones, and adds the 1.2.0 extras', async () => {
    mocks.getStatistics.mockResolvedValue({
      busiest_channels_24h: [],
      contact_count: 10,
      repeater_count: 3,
      channel_count: 5,
      total_packets: 200,
      decrypted_packets: 150,
      undecrypted_packets: 50,
      total_dms: 25,
      total_channel_messages: 80,
      total_outgoing: 30,
      contacts_heard: COUNTS,
      repeaters_heard: COUNTS,
      known_channels_active: COUNTS,
      path_hash_width_24h: {
        total_packets: 0,
        single_byte: 0,
        double_byte: 0,
        triple_byte: 0,
        single_byte_pct: 0,
        double_byte_pct: 0,
        triple_byte_pct: 0,
      },
      region_scope_24h: {
        total_messages: 0,
        scoped_messages: 0,
        scoped_pct: 0,
        false_positive_floor: 0,
        total_senders: 0,
        scoped_senders: 0,
        scoped_senders_pct: 0,
      },
      packets_per_hour_72h: [],
      noise_floor_24h: null,
    });
    const { container } = render(<SettingsStatisticsSection />);
    expect(await screen.findByRole('heading', { name: 'Network' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Packets' })).toBeInTheDocument();
    expect(container.querySelector('[role="separator"], [data-orientation]')).toBeNull();
    expect(container.innerHTML).not.toMatch(/font-(bold|semibold)/);
    expect(screen.getByText('Channels').parentElement?.className).toMatch(/col-span-2/);
    const table = screen.getByRole('table');
    expect(screen.getByRole('rowheader', { name: 'Known-channels active' })).toBeInTheDocument();
    expect(table.querySelector('thead tr')?.className).toMatch(/text-xs/);
    expect(screen.getByRole('heading', { name: 'Record keeping' })).toBeInTheDocument();
    expect(screen.getByText('keep stub')).toBeInTheDocument();
    expect(screen.getByText('diagnostics stub')).toBeInTheDocument();
  });
});
