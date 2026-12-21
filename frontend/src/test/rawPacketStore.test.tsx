import { act, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ConversationPane } from '../components/ConversationPane';
import {
  BoundedUniqueQueue,
  clearRawPackets,
  getRawPacketStatsSession,
  getRawPackets,
  recordRawPacket,
  resetRawPacketStore,
  seedRawPacketStore,
  subscribeThrottled,
  useRawPackets,
} from '../stores/rawPacketStore';
import { getRawPacketObservationKey } from '../utils/rawPacketIdentity';
import { MAX_RAW_PACKET_STATS_OBSERVATIONS } from '../utils/rawPacketStats';
import type {
  Channel,
  Contact,
  Conversation,
  HealthStatus,
  Message,
  RadioConfig,
  RawPacket,
} from '../types';
import type { RawPacketStatsSessionState } from '../utils/rawPacketStats';

const mocks = vi.hoisted(() => ({
  messageList: vi.fn(() => <div data-testid="message-list" />),
}));

vi.mock('../components/MessageList', () => ({
  MessageList: mocks.messageList,
}));

vi.mock('../components/ChatHeader', () => ({
  ChatHeader: () => <div data-testid="chat-header" />,
}));

function createPacket(overrides: Partial<RawPacket> = {}): RawPacket {
  return {
    id: 1,
    observation_id: 1,
    timestamp: 1700000000,
    data: 'aabb',
    payload_type: 'GROUP_TEXT',
    snr: 7.5,
    rssi: -80,
    decrypted: false,
    decrypted_info: null,
    ...overrides,
  };
}

/** A stats session already holding `count` distinct observations, for trim-boundary tests. */
function sessionAtObservationCap(count: number): RawPacketStatsSessionState {
  return {
    sessionStartedAt: 1700000000000,
    totalObservedPackets: count,
    trimmedObservationCount: 0,
    observations: Array.from({ length: count }, (_, i) => ({
      observationKey: `seeded-${i}`,
      timestamp: 1700000000 + i,
      payloadType: 'GROUP_TEXT',
      routeType: 'Flood',
      decrypted: false,
      rssi: null,
      snr: null,
      sourceKey: null,
      sourceLabel: null,
      pathTokenCount: 0,
      pathSignature: null,
    })),
  };
}

const channel: Channel = {
  key: '8B3387E9C5CDEA6AC9E5EDBAA115CD72',
  name: 'Public',
  is_hashtag: false,
  on_radio: false,
  last_read_at: null,
  favorite: false,
  muted: false,
};

const config: RadioConfig = {
  public_key: 'aa'.repeat(32),
  name: 'Radio',
  lat: 1,
  lon: 2,
  tx_power: 17,
  max_tx_power: 22,
  radio: { freq: 910.525, bw: 62.5, sf: 7, cr: 5 },
  path_hash_mode: 0,
  path_hash_mode_supported: true,
};

const health: HealthStatus = {
  status: 'ok',
  radio_connected: true,
  radio_initializing: false,
  connection_info: 'serial',
  database_size_mb: 1,
  oldest_undecrypted_timestamp: null,
  fanout_statuses: {},
  bots_disabled: false,
};

const message: Message = {
  id: 1,
  type: 'CHAN',
  conversation_key: channel.key,
  text: 'hello',
  sender_timestamp: 1700000000,
  received_at: 1700000001,
  paths: null,
  txt_type: 0,
  signature: null,
  sender_key: null,
  outgoing: false,
  acked: 0,
  sender_name: null,
};

const rawPacketStatsSession: RawPacketStatsSessionState = {
  sessionStartedAt: 1_700_000_000_000,
  totalObservedPackets: 0,
  trimmedObservationCount: 0,
  observations: [],
};

/* eslint-disable @typescript-eslint/no-explicit-any */
function chatPaneProps(): any {
  return {
    activeConversation: { type: 'channel', id: channel.key, name: channel.name } as Conversation,
    contacts: [] as Contact[],
    channels: [channel],
    rawPacketStatsSession,
    config,
    health,
    notificationsSupported: true,
    notificationsEnabled: false,
    notificationsPermission: 'granted' as const,
    messages: [message],
    messagesLoading: false,
    loadingOlder: false,
    hasOlderMessages: false,
    unreadMarkerLastReadAt: undefined,
    targetMessageId: null,
    hasNewerMessages: false,
    loadingNewer: false,
    messageInputRef: { current: null },
    onTrace: vi.fn(async () => {}),
    onRunTracePath: vi.fn(async () => ({ path_len: 0, timeout_seconds: 5, nodes: [] })),
    onPathDiscovery: vi.fn(async () => {
      throw new Error('unused');
    }),
    onToggleFavorite: vi.fn(async () => {}),
    onToggleMute: vi.fn(async () => {}),
    onDeleteContact: vi.fn(async () => {}),
    onDeleteChannel: vi.fn(async () => {}),
    onSetChannelFloodScopeOverride: vi.fn(async () => {}),
    onSelectConversation: vi.fn(),
    onOpenContactInfo: vi.fn(),
    onOpenChannelInfo: vi.fn(),
    onSenderClick: vi.fn(),
    onLoadOlder: vi.fn(async () => {}),
    onResendChannelMessage: vi.fn(async () => {}),
    onTargetReached: vi.fn(),
    onLoadNewer: vi.fn(async () => {}),
    onJumpToBottom: vi.fn(),
    onDismissUnreadMarker: vi.fn(),
    onSendMessage: vi.fn(async () => {}),
    onToggleNotifications: vi.fn(),
    trackedTelemetryRepeaters: [],
    onToggleTrackedTelemetry: vi.fn(async () => {}),
    repeaterAutoLoginKey: null,
    onClearRepeaterAutoLogin: vi.fn(),
  };
}

describe('rawPacketStore', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    resetRawPacketStore();
  });

  it('appends packets and counts them in the session stats', () => {
    recordRawPacket(createPacket({ id: 1, observation_id: 1 }));
    recordRawPacket(createPacket({ id: 2, observation_id: 2 }));

    expect(getRawPackets()).toHaveLength(2);
    expect(getRawPacketStatsSession().totalObservedPackets).toBe(2);
  });

  it('ignores a repeat of the same observation', () => {
    recordRawPacket(createPacket({ id: 1, observation_id: 9 }));
    recordRawPacket(createPacket({ id: 1, observation_id: 9 }));

    expect(getRawPackets()).toHaveLength(1);
    expect(getRawPacketStatsSession().totalObservedPackets).toBe(1);
  });

  it('caps the buffer at the requested size, keeping the newest packets', () => {
    for (let i = 1; i <= 5; i++) {
      recordRawPacket(createPacket({ id: i, observation_id: i }), 3);
    }

    expect(getRawPackets().map((p) => p.id)).toEqual([3, 4, 5]);
  });

  it('keeps session stats across a reconnect clear', () => {
    recordRawPacket(createPacket({ id: 1, observation_id: 1 }));
    clearRawPackets();

    expect(getRawPackets()).toEqual([]);
    expect(getRawPacketStatsSession().totalObservedPackets).toBe(1);
  });

  it('notifies subscribed views when a packet arrives', () => {
    function PacketCount() {
      return <span data-testid="count">{useRawPackets().length}</span>;
    }
    render(<PacketCount />);
    expect(screen.getByTestId('count').textContent).toBe('0');

    act(() => recordRawPacket(createPacket({ id: 1, observation_id: 1 })));

    expect(screen.getByTestId('count').textContent).toBe('1');
  });

  /**
   * Asserted through a mounted subscriber rather than getRawPackets(), because the
   * failure mode is specifically a missing emit(): the module state would be correct
   * while every view kept rendering packets that no longer exist. On a quiet mesh the
   * next packet — and so the next repaint — can be minutes away.
   */
  it('notifies subscribed views when the buffer is cleared on reconnect', () => {
    function PacketCount() {
      return <span data-testid="count">{useRawPackets().length}</span>;
    }
    act(() => recordRawPacket(createPacket({ id: 1, observation_id: 1 })));
    render(<PacketCount />);
    expect(screen.getByTestId('count').textContent).toBe('1');

    act(() => clearRawPackets());

    expect(screen.getByTestId('count').textContent).toBe('0');
  });

  it('does not hand out a snapshot the seeding caller can still mutate', () => {
    const fixture = [createPacket({ id: 1, observation_id: 1 })];
    seedRawPacketStore({ packets: fixture });

    fixture.push(createPacket({ id: 2, observation_id: 2 }));

    // Aliasing the caller's array would mutate the live snapshot in place. Because
    // useSyncExternalStore compares snapshots with Object.is, the identity would not
    // change and React would bail out of every later render for good.
    expect(getRawPackets()).toHaveLength(1);
  });

  /**
   * MAX_RAW_PACKET_STATS_OBSERVATIONS is 20k, far past what a test can reach by
   * recording, so the trim boundary is exercised by seeding a session that already
   * sits on it. Without this, both the `<=` comparison and the trimmed-count
   * arithmetic can be broken without any test noticing.
   */
  it('retains exactly the observation cap before trimming starts', () => {
    seedRawPacketStore({
      statsSession: sessionAtObservationCap(MAX_RAW_PACKET_STATS_OBSERVATIONS - 1),
    });

    recordRawPacket(createPacket({ id: 999999, observation_id: 999999 }));

    const session = getRawPacketStatsSession();
    expect(session.observations).toHaveLength(MAX_RAW_PACKET_STATS_OBSERVATIONS);
    expect(session.trimmedObservationCount).toBe(0);
  });

  it('trims the oldest observation once the cap is exceeded', () => {
    seedRawPacketStore({
      statsSession: sessionAtObservationCap(MAX_RAW_PACKET_STATS_OBSERVATIONS),
    });

    recordRawPacket(createPacket({ id: 999999, observation_id: 999999 }));

    const session = getRawPacketStatsSession();
    expect(session.observations).toHaveLength(MAX_RAW_PACKET_STATS_OBSERVATIONS);
    expect(session.trimmedObservationCount).toBe(1);
    // The evicted entry is the oldest, not the newest
    expect(session.observations[0].observationKey).not.toBe('seeded-0');
  });

  /**
   * The reason this store exists: overheard traffic used to live in App state, so every
   * packet re-rendered the whole message list. That cost scales with history length and
   * made typing in a busy channel crawl.
   */
  it('does not re-render the chat message list when packets arrive', () => {
    render(<ConversationPane {...chatPaneProps()} />);
    expect(screen.getByTestId('message-list')).toBeInTheDocument();

    const rendersAfterMount = mocks.messageList.mock.calls.length;
    act(() => {
      for (let i = 1; i <= 25; i++) {
        recordRawPacket(createPacket({ id: i, observation_id: i }));
      }
    });

    expect(getRawPackets()).toHaveLength(25);
    expect(mocks.messageList.mock.calls.length).toBe(rendersAfterMount);
  });
});

describe('BoundedUniqueQueue', () => {
  function queue() {
    return new BoundedUniqueQueue<RawPacket>(getRawPacketObservationKey);
  }

  it('drops a repeat of the same observation_id', () => {
    const q = queue();
    expect(q.push(createPacket({ id: 1, observation_id: 7 }), 10).added).toBe(true);
    expect(q.push(createPacket({ id: 1, observation_id: 7 }), 10).added).toBe(false);
    expect(q.size).toBe(1);
  });

  it('keeps observation_id semantics: same row id, new observation is a new entry', () => {
    const q = queue();
    q.push(createPacket({ id: 5, observation_id: 1 }), 10);
    q.push(createPacket({ id: 5, observation_id: 2 }), 10);
    // Without observation_id the DB id is the identity.
    q.push(createPacket({ id: 6, observation_id: undefined }), 10);
    q.push(createPacket({ id: 6, observation_id: undefined }), 10);

    expect(q.items.map(getRawPacketObservationKey)).toEqual(['obs-1', 'obs-2', 'db-6']);
    expect(q.items.map((p) => p.observation_id)).toEqual([1, 2, undefined]);
  });

  it('caps at the limit, oldest out first, arrival order kept', () => {
    const q = queue();
    let evicted = 0;
    for (let i = 1; i <= 6; i++) {
      evicted += q.push(createPacket({ id: i, observation_id: i }), 4).evicted;
    }
    expect(q.items.map((p) => p.observation_id)).toEqual([3, 4, 5, 6]);
    expect(evicted).toBe(2);
  });

  it('forgets evicted identities so a later re-send is accepted', () => {
    const q = queue();
    q.push(createPacket({ observation_id: 1 }), 2);
    q.push(createPacket({ observation_id: 2 }), 2);
    q.push(createPacket({ observation_id: 3 }), 2);

    expect(q.has('obs-1')).toBe(false);
    expect(q.push(createPacket({ observation_id: 1 }), 2).added).toBe(true);
    expect(q.items.map((p) => p.observation_id)).toEqual([3, 1]);
  });

  it('shrinks to a lowered cap in one step', () => {
    const q = queue();
    for (let i = 1; i <= 5; i++) q.push(createPacket({ observation_id: i }), 10);
    const { evicted } = q.push(createPacket({ observation_id: 6 }), 2);
    expect(evicted).toBe(4);
    expect(q.items.map((p) => p.observation_id)).toEqual([5, 6]);
  });

  it('hands out a new snapshot on change and the same one on a duplicate', () => {
    const q = queue();
    q.push(createPacket({ observation_id: 1 }), 10);
    const first = q.items;
    q.push(createPacket({ observation_id: 1 }), 10);
    expect(q.items).toBe(first);
    q.push(createPacket({ observation_id: 2 }), 10);
    expect(q.items).not.toBe(first);
    expect(first).toHaveLength(1);
  });

  it('rebuilds identities on replace and empties on clear', () => {
    const q = queue();
    q.replace([createPacket({ observation_id: 1 }), createPacket({ observation_id: 2 })]);
    expect(q.push(createPacket({ observation_id: 2 }), 10).added).toBe(false);
    q.clear();
    expect(q.size).toBe(0);
    expect(q.push(createPacket({ observation_id: 2 }), 10).added).toBe(true);
  });
});

describe('subscribeThrottled', () => {
  beforeEach(() => {
    resetRawPacketStore();
  });

  it('repaints at once, then coalesces a burst into one trailing call', () => {
    vi.useFakeTimers();
    try {
      const listener = vi.fn();
      const unsubscribe = subscribeThrottled(listener, 150);

      recordRawPacket(createPacket({ id: 1, observation_id: 1 }));
      expect(listener).toHaveBeenCalledTimes(1);

      for (let i = 2; i <= 20; i++) {
        recordRawPacket(createPacket({ id: i, observation_id: i }));
      }
      expect(listener).toHaveBeenCalledTimes(1);

      vi.advanceTimersByTime(150);
      expect(listener).toHaveBeenCalledTimes(2);
      expect(getRawPackets()).toHaveLength(20);

      unsubscribe();
      recordRawPacket(createPacket({ id: 99, observation_id: 99 }));
      vi.advanceTimersByTime(500);
      expect(listener).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });
});
