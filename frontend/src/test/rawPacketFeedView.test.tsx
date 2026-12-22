import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import {
  PACKETS_WIDE_QUERY,
  RawPacketFeedView,
  formatSinceLabel,
} from '../components/RawPacketFeedView';
import { resetRawPacketStore, seedRawPacketStore } from '../stores/rawPacketStore';
import type { RawPacketStatsSessionState } from '../utils/rawPacketStats';
import type { Channel, Contact, RawPacket } from '../types';

const GROUP_TEXT_PACKET_HEX =
  '150065332C4B9FF6F93FFA38376DDAB59519E19D3D95FDB68195B70493D62D080FC9AA96F1557D6B8914D9E0BFB3482A2D70872111249E8EBF424073FB22355899EE67A72B9D7BBF84D711F762BDF097363945A227FD072D3435769CBC7432AE4064C88CDAC56BF7D1FDC4D2F88D6784B7FD7FF92BD7D9CEC78CFE5ECB30099A4F564CCACF430905606B87B864881F2265F16A6D7DC41D03F6AA519C4CDA6C9028D7EA1BA6';

const TEST_CHANNEL: Channel = {
  key: '6503913E7467E195E3E044B7A8D2F7F5',
  name: '#lantern',
  is_hashtag: true,
  on_radio: false,
  last_read_at: null,
  favorite: false,
  muted: false,
};

const COLLIDING_TEST_CHANNEL: Channel = {
  ...TEST_CHANNEL,
  name: '#collision',
};

function createSession(
  overrides: Partial<RawPacketStatsSessionState> = {}
): RawPacketStatsSessionState {
  return {
    sessionStartedAt: 1_700_000_000_000,
    totalObservedPackets: 3,
    trimmedObservationCount: 0,
    observations: [
      {
        observationKey: 'obs-1',
        timestamp: 1_700_000_000,
        payloadType: 'Advert',
        routeType: 'Flood',
        decrypted: false,
        rssi: -70,
        snr: 6,
        sourceKey: 'AA11',
        sourceLabel: 'AA11',
        pathTokenCount: 1,
        pathSignature: '01',
      },
      {
        observationKey: 'obs-2',
        timestamp: 1_700_000_030,
        payloadType: 'TextMessage',
        routeType: 'Direct',
        decrypted: true,
        rssi: -66,
        snr: 7,
        sourceKey: 'BB22',
        sourceLabel: 'BB22',
        pathTokenCount: 0,
        pathSignature: null,
      },
      {
        observationKey: 'obs-3',
        timestamp: 1_700_000_050,
        payloadType: 'Ack',
        routeType: 'Direct',
        decrypted: true,
        rssi: -80,
        snr: 4,
        sourceKey: 'BB22',
        sourceLabel: 'BB22',
        pathTokenCount: 0,
        pathSignature: null,
      },
    ],
    ...overrides,
  };
}

function createContact(overrides: Partial<Contact> = {}): Contact {
  return {
    public_key: 'aa11bb22cc33' + '0'.repeat(52),
    name: 'Alpha',
    type: 1,
    flags: 0,
    direct_path: null,
    direct_path_len: 0,
    direct_path_hash_mode: 0,
    last_advert: 1_700_000_000,
    lat: null,
    lon: null,
    last_seen: null,
    on_radio: false,
    favorite: false,
    last_contacted: null,
    last_read_at: null,
    first_seen: null,
    ...overrides,
  };
}

function renderView({
  packets = [],
  contacts = [],
  channels = [],
  rawPacketStatsSession = createSession(),
}: {
  packets?: RawPacket[];
  contacts?: Contact[];
  channels?: Channel[];
  rawPacketStatsSession?: RawPacketStatsSessionState;
} = {}) {
  seedRawPacketStore({ packets, statsSession: rawPacketStatsSession });
  return render(<RawPacketFeedView contacts={contacts} channels={channels} />);
}

describe('RawPacketFeedView', () => {
  beforeEach(() => {
    resetRawPacketStore();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('opens a stats drawer with window controls and grouped summaries', () => {
    renderView();

    expect(screen.getByRole('heading', { name: 'Packets' })).toBeInTheDocument();
    expect(screen.queryByText('Packet Types')).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /show stats/i }));

    expect(screen.getByLabelText('Stats window')).toBeInTheDocument();
    expect(screen.getByText('Packet Types')).toBeInTheDocument();
    expect(screen.getByText('Hop Byte Width')).toBeInTheDocument();
    expect(screen.getByText('Most-Heard Neighbors')).toBeInTheDocument();
    expect(screen.getByText('Traffic Timeline')).toBeInTheDocument();
  });

  it('shows an Autoscroll toggle that is ticked by default and can be unchecked', () => {
    renderView();

    const autoscroll = screen.getByLabelText('Autoscroll') as HTMLInputElement;
    expect(autoscroll.checked).toBe(true);

    fireEvent.click(autoscroll);
    expect((screen.getByLabelText('Autoscroll') as HTMLInputElement).checked).toBe(false);
  });

  it('analyzes a pasted raw packet without adding it to the live feed', () => {
    renderView({ channels: [TEST_CHANNEL] });

    fireEvent.click(screen.getByRole('button', { name: 'Analyze Packet' }));

    expect(screen.getByRole('heading', { name: 'Analyze Packet' })).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText('Packet Hex'), {
      target: { value: GROUP_TEXT_PACKET_HEX },
    });

    expect(screen.getByText('Full packet hex')).toBeInTheDocument();
    expect(screen.getByText('Packet fields')).toBeInTheDocument();
    expect(screen.getByText('Payload fields')).toBeInTheDocument();
  });

  it('shows stats by default on a wide screen', () => {
    vi.stubGlobal(
      'matchMedia',
      vi.fn().mockImplementation((query: string) => ({
        matches: query === PACKETS_WIDE_QUERY,
        media: query,
        onchange: null,
        addListener: vi.fn(),
        removeListener: vi.fn(),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        dispatchEvent: vi.fn(),
      }))
    );

    renderView();

    expect(screen.getByText('Packet Types')).toBeInTheDocument();
    expect(screen.getByText('Hop Byte Width')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /hide stats/i })).toBeInTheDocument();
  });

  it('starts with stats closed and filters behind a button below 960 px or 500 px high', () => {
    expect(PACKETS_WIDE_QUERY).toBe('(min-width: 960px) and (min-height: 500px)');
    // A 768-959 px pane used to open stats by default; now only the wide query does.
    vi.stubGlobal(
      'matchMedia',
      vi.fn().mockImplementation((query: string) => ({
        matches: query === '(min-width: 768px)',
        media: query,
        onchange: null,
        addListener: vi.fn(),
        removeListener: vi.fn(),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        dispatchEvent: vi.fn(),
      }))
    );

    renderView();

    expect(screen.getByRole('button', { name: /show stats/i })).toBeInTheDocument();
    const filtersButton = screen.getByRole('button', { name: /show filters/i });
    expect(filtersButton.className).toContain(
      '[@media(min-width:960px)_and_(min-height:500px)]:hidden'
    );
  });

  it('writes every wide-pane class whole in the source and stacks stats below the wide rule', () => {
    // Tailwind compiles only class names it can read whole in the source; a variant
    // built from a constant shipped no CSS and hid the desktop filters in 1.2.0.
    const source = readFileSync(resolve(__dirname, '../components/RawPacketFeedView.tsx'), 'utf8');
    const wide = '[@media(min-width:960px)_and_(min-height:500px)]';
    renderView();
    fireEvent.click(screen.getByRole('button', { name: /show stats/i }));
    const classes = new Set(
      Array.from(document.querySelectorAll('[class]')).flatMap((el) =>
        (el.getAttribute('class') ?? '').split(/\s+/)
      )
    );
    expect(classes).toContain(`${wide}:flex`);
    expect(classes).toContain(`${wide}:hidden`);
    for (const name of classes) {
      if (name.startsWith('[@media')) expect(source, name).toContain(name);
    }
    // Stats go side by side only on the same wide rule the filters use, and no
    // divider line separates them from the rows.
    const body = screen.getByTestId('packets-body');
    const stats = screen.getByTestId('packets-stats');
    expect(body.className).toContain(`${wide}:flex-row`);
    expect(stats.className).toContain(`${wide}:min-w-[30rem]`);
    for (const el of [body, stats, stats.previousElementSibling as HTMLElement]) {
      expect(el.className).not.toMatch(/(^|\s)md:/);
      expect(el.className).not.toMatch(/border-[tlrb]\b|(^|\s)border(\s|$)/);
    }
  });

  it('on a compact pane the filters scroll in their own box and stats take over the rows', () => {
    // 844x390 left 183 px under the toolbar: the rows kept 180 px and Show Stats got
    // nothing; at 320x568 the open filters ran off the screen with no way to scroll.
    const wide = '[@media(min-width:960px)_and_(min-height:500px)]';
    renderView();
    const body = screen.getByTestId('packets-body');
    const rows = screen.getByTestId('packets-rows');
    expect(body.className).toContain('min-h-[96px]');
    expect(rows.className).not.toMatch(/min-h-\[180px\]/);

    fireEvent.click(screen.getByRole('button', { name: /show filters/i }));
    const filters = screen.getByTestId('packets-filters');
    expect(within(filters).getByLabelText('Filter loaded packets by hex substring')).toBeVisible();
    expect(within(filters).getByLabelText('Autoscroll')).toBeVisible();
    expect(filters.className).toMatch(/(^|\s)overflow-y-auto(\s|$)/);
    expect(filters.className).toMatch(/(^|\s)min-h-0(\s|$)/);
    expect(filters.className).toContain(`${wide}:hidden`);
    // A sibling of the rows in the pane's column, so it gives way to them.
    expect(filters.nextElementSibling).toBe(body);
    expect(rows).not.toHaveClass('hidden');

    fireEvent.click(screen.getByRole('button', { name: /show stats/i }));
    expect(screen.queryByTestId('packets-filters')).not.toBeInTheDocument();
    const stats = screen.getByTestId('packets-stats');
    expect(stats).toHaveClass('flex-1');
    expect(stats.className).not.toMatch(/(^|\s)max-h-/);
    expect(rows).toHaveClass('hidden', `${wide}:block`);
    expect(screen.getByText('Packet Types')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /hide stats/i }));
    expect(rows).not.toHaveClass('hidden');
    expect(screen.getByTestId('packets-stats')).toHaveClass('max-h-0');
  });

  it('labels the stats start as "Since" with a 24 h time, adding the day when not today', () => {
    const now = new Date(2024, 0, 2, 9, 0, 0).getTime();
    expect(formatSinceLabel(new Date(2024, 0, 2, 4, 3, 2).getTime(), now)).toMatch(
      /^Since 04:03:02$/
    );
    const earlier = formatSinceLabel(new Date(2024, 0, 1, 23, 5, 9).getTime(), now);
    expect(earlier).toMatch(/^Since .+, 23:05:09$/);
    expect(earlier).toMatch(/Jan/);
  });

  it('refreshes coverage when packet or session props update without counter deltas', () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2024-01-01T00:00:30Z'));

    const initialPackets: RawPacket[] = [];
    const nextPackets: RawPacket[] = [
      {
        id: 1,
        timestamp: 1_704_067_255,
        data: '00',
        decrypted: false,
        payload_type: 'Unknown',
        rssi: null,
        snr: null,
        observation_id: 1,
        decrypted_info: null,
      },
    ];
    const initialSession = createSession({
      sessionStartedAt: Date.parse('2024-01-01T00:00:00Z'),
      totalObservedPackets: 10,
      trimmedObservationCount: 1,
      observations: [
        {
          observationKey: 'obs-1',
          timestamp: 1_704_067_220,
          payloadType: 'Advert',
          routeType: 'Flood',
          decrypted: false,
          rssi: -70,
          snr: 6,
          sourceKey: 'AA11',
          sourceLabel: 'AA11',
          pathTokenCount: 1,
          pathSignature: '01',
        },
      ],
    });

    renderView({
      packets: initialPackets,
      rawPacketStatsSession: initialSession,
      contacts: [],
    });

    fireEvent.click(screen.getByRole('button', { name: /show stats/i }));
    fireEvent.change(screen.getByLabelText('Stats window'), { target: { value: '1m' } });
    expect(screen.getByText(/10 sec of the selected 1 min recorded/i)).toBeInTheDocument();

    vi.setSystemTime(new Date('2024-01-01T00:01:10Z'));
    act(() => seedRawPacketStore({ packets: nextPackets, statsSession: initialSession }));
    expect(screen.getByText(/50 sec of the selected 1 min recorded/i)).toBeInTheDocument();

    vi.setSystemTime(new Date('2024-01-01T00:01:30Z'));
    const nextSession = {
      ...initialSession,
      sessionStartedAt: Date.parse('2024-01-01T00:01:00Z'),
      observations: [
        {
          ...initialSession.observations[0],
          timestamp: 1_704_067_280,
        },
      ],
    };
    act(() => seedRawPacketStore({ packets: nextPackets, statsSession: nextSession }));
    expect(screen.getByText(/10 sec of the selected 1 min recorded/i)).toBeInTheDocument();

    vi.useRealTimers();
  });

  it('resolves neighbor labels from matching contacts when identity is available', () => {
    renderView({
      rawPacketStatsSession: createSession({
        totalObservedPackets: 1,
        observations: [
          {
            observationKey: 'obs-1',
            timestamp: 1_700_000_000,
            payloadType: 'Advert',
            routeType: 'Flood',
            decrypted: false,
            rssi: -70,
            snr: 6,
            sourceKey: 'AA11BB22CC33',
            sourceLabel: 'AA11BB22CC33',
            pathTokenCount: 1,
            pathSignature: '01',
          },
        ],
      }),
      contacts: [createContact()],
    });

    fireEvent.click(screen.getByRole('button', { name: /show stats/i }));
    fireEvent.change(screen.getByLabelText('Stats window'), { target: { value: 'session' } });
    expect(screen.getAllByText('Alpha').length).toBeGreaterThan(0);
    expect(screen.getByText('Strongest neighbor')).toBeInTheDocument();
    expect(screen.getByText('-70 dBm best heard')).toBeInTheDocument();
  });

  it('marks unresolved neighbor identities explicitly', () => {
    renderView({
      rawPacketStatsSession: createSession({
        totalObservedPackets: 1,
        observations: [
          {
            observationKey: 'obs-1',
            timestamp: 1_700_000_000,
            payloadType: 'Advert',
            routeType: 'Flood',
            decrypted: false,
            rssi: -70,
            snr: 6,
            sourceKey: 'DEADBEEF1234',
            sourceLabel: 'DEADBEEF1234',
            pathTokenCount: 1,
            pathSignature: '01',
          },
        ],
      }),
      contacts: [],
    });

    fireEvent.click(screen.getByRole('button', { name: /show stats/i }));
    fireEvent.change(screen.getByLabelText('Stats window'), { target: { value: 'session' } });
    expect(screen.getAllByText('Identity not resolvable').length).toBeGreaterThan(0);
  });

  it('collapses uniquely resolved hash buckets into the same visible contact row', () => {
    const alphaContact = createContact({
      public_key: 'aa11bb22cc33' + '0'.repeat(52),
      name: 'Alpha',
    });

    renderView({
      rawPacketStatsSession: createSession({
        totalObservedPackets: 2,
        observations: [
          {
            observationKey: 'obs-1',
            timestamp: 1_700_000_000,
            payloadType: 'TextMessage',
            routeType: 'Direct',
            decrypted: true,
            rssi: -70,
            snr: 6,
            sourceKey: 'hash1:AA',
            sourceLabel: 'AA',
            pathTokenCount: 0,
            pathSignature: null,
          },
          {
            observationKey: 'obs-2',
            timestamp: 1_700_000_030,
            payloadType: 'TextMessage',
            routeType: 'Direct',
            decrypted: true,
            rssi: -67,
            snr: 7,
            sourceKey: alphaContact.public_key.toUpperCase(),
            sourceLabel: alphaContact.public_key.slice(0, 12).toUpperCase(),
            pathTokenCount: 0,
            pathSignature: null,
          },
        ],
      }),
      contacts: [alphaContact],
    });

    fireEvent.click(screen.getByRole('button', { name: /show stats/i }));
    fireEvent.change(screen.getByLabelText('Stats window'), { target: { value: 'session' } });

    expect(screen.getAllByText('Alpha').length).toBeGreaterThan(0);
    expect(screen.queryByText('Identity not resolvable')).not.toBeInTheDocument();
  });

  describe('empty states and counts', () => {
    function makePacket(id: number): RawPacket {
      return {
        id,
        observation_id: id,
        timestamp: 1_700_000_000 + id,
        data: '000000000000',
        decrypted: false,
        payload_type: 'Unknown',
        rssi: -88,
        snr: 3.5,
        decrypted_info: null,
      };
    }

    it('says it is waiting for traffic when the buffer is empty', () => {
      renderView();
      expect(screen.getByText('Waiting for traffic')).toBeInTheDocument();
      expect(screen.getByText('0 buffered')).toBeInTheDocument();
    });

    it('shows "All types hidden" with a reset when every type is off', () => {
      renderView({ packets: [makePacket(1), makePacket(2)] });

      fireEvent.click(screen.getAllByLabelText('All')[0]);
      expect(screen.getByText('All types hidden')).toBeInTheDocument();
      expect(screen.getByText('0 matching of 2 buffered')).toBeInTheDocument();

      fireEvent.click(screen.getByRole('button', { name: 'Reset filters' }));
      expect(screen.queryByText('All types hidden')).not.toBeInTheDocument();
      expect(screen.getByText('2 buffered')).toBeInTheDocument();
    });

    it('shows an SNR meter for recent packets', () => {
      renderView({ packets: [makePacket(1), makePacket(2)] });
      expect(screen.getByRole('img', { name: 'SNR of the last 2 packets' })).toBeInTheDocument();
      expect(screen.getByText('3.5 dB')).toBeInTheDocument();
    });
  });

  describe('hex filter', () => {
    function makePacket(id: number, data: string): RawPacket {
      return {
        id,
        observation_id: id,
        timestamp: 1_700_000_000 + id,
        data,
        decrypted: false,
        payload_type: 'Unknown',
        rssi: null,
        snr: null,
        decrypted_info: null,
      };
    }

    const HEX_FILTER_LABEL = 'Filter loaded packets by hex substring';

    it('filters the feed to packets whose raw hex contains the query', () => {
      renderView({ packets: [makePacket(1, 'aa11bb22'), makePacket(2, 'cc33dd44')] });

      expect(screen.getByText('AA11BB22')).toBeInTheDocument();
      expect(screen.getByText('CC33DD44')).toBeInTheDocument();

      fireEvent.change(screen.getByLabelText(HEX_FILTER_LABEL), { target: { value: 'aa11' } });

      expect(screen.getByText('AA11BB22')).toBeInTheDocument();
      expect(screen.queryByText('CC33DD44')).not.toBeInTheDocument();
      expect(screen.getByText('1 matching of 2 buffered')).toBeInTheDocument();
    });

    it('normalizes 0x prefix, colons, whitespace, and case in the query', () => {
      renderView({ packets: [makePacket(1, 'aabbcc'), makePacket(2, 'ddeeff')] });

      fireEvent.change(screen.getByLabelText(HEX_FILTER_LABEL), {
        target: { value: '0xAA:BB CC' },
      });

      expect(screen.getByText('AABBCC')).toBeInTheDocument();
      expect(screen.queryByText('DDEEFF')).not.toBeInTheDocument();
    });

    it('shows a hint and matches nothing for a non-hex query', () => {
      renderView({ packets: [makePacket(1, 'aabbcc')] });

      fireEvent.change(screen.getByLabelText(HEX_FILTER_LABEL), { target: { value: 'zzz' } });

      expect(screen.getByText('Enter hex only')).toBeInTheDocument();
      expect(screen.queryByText('AABBCC')).not.toBeInTheDocument();
      expect(screen.getByText('No matching packets')).toBeInTheDocument();
    });

    it('restores the full feed when the filter is cleared', () => {
      renderView({ packets: [makePacket(1, 'aabbcc'), makePacket(2, 'ddeeff')] });

      fireEvent.change(screen.getByLabelText(HEX_FILTER_LABEL), { target: { value: 'aa' } });
      expect(screen.queryByText('DDEEFF')).not.toBeInTheDocument();

      const clear = screen.getByRole('button', { name: 'Clear hex filter' });
      // A full 44 px target, not a narrow strip.
      expect(clear.className).toMatch(/\bh-11\b/);
      expect(clear.className).toMatch(/\bw-11\b/);
      fireEvent.click(clear);

      expect(screen.getByText('AABBCC')).toBeInTheDocument();
      expect(screen.getByText('DDEEFF')).toBeInTheDocument();
    });
  });

  it('opens a packet detail modal from the raw feed and decrypts channel messages when a key is loaded', () => {
    renderView({
      packets: [
        {
          id: 1,
          observation_id: 10,
          timestamp: 1_700_000_000,
          data: GROUP_TEXT_PACKET_HEX,
          decrypted: false,
          payload_type: 'GroupText',
          rssi: -72,
          snr: 5.5,
          decrypted_info: null,
        },
      ],
      channels: [TEST_CHANNEL],
    });

    fireEvent.click(screen.getByRole('button', { name: /gt from rowan node/i }));

    expect(screen.getByText('Packet Details')).toBeInTheDocument();
    expect(screen.getByText('Payload fields')).toBeInTheDocument();
    expect(screen.getByText('Full packet hex')).toBeInTheDocument();
    expect(screen.getByText('#lantern')).toBeInTheDocument();
    expect(screen.getByText(/bytes · decrypted/i)).toBeInTheDocument();
    expect(screen.getAllByText(/sender: rowan node/i).length).toBeGreaterThan(0);
    expect(
      screen.getByText(/hello there; everybody who knows the name can read this hashtag room/i)
    ).toBeInTheDocument();
  });

  it('does not guess a channel name when multiple loaded channels collide on the group hash', () => {
    renderView({
      packets: [
        {
          id: 1,
          observation_id: 10,
          timestamp: 1_700_000_000,
          data: GROUP_TEXT_PACKET_HEX,
          decrypted: false,
          payload_type: 'GroupText',
          rssi: -72,
          snr: 5.5,
          decrypted_info: null,
        },
      ],
      channels: [TEST_CHANNEL, COLLIDING_TEST_CHANNEL],
    });

    fireEvent.click(screen.getByRole('button', { name: /gt from rowan node/i }));

    expect(screen.getByText(/channel hash 65/i)).toBeInTheDocument();
    expect(screen.queryByText('#lantern')).not.toBeInTheDocument();
    expect(screen.queryByText('#collision')).not.toBeInTheDocument();
  });
});
