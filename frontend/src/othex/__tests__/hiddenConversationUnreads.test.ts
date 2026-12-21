import { act, renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { api } from '../../api';
import { useUnreadCounts } from '../../hooks/useUnreadCounts';
import { isConversationPaneVisible } from '../navStore';
import { resetReadGateForTest, setAtLatest } from '../chat/readGate';
import type { Conversation, Message, UnreadCounts } from '../../types';
import { getStateKey } from '../../utils/conversationState';

vi.mock('../../api', () => ({
  api: {
    getUnreads: vi.fn(),
    markChannelRead: vi.fn().mockResolvedValue({ status: 'ok', key: '' }),
    markContactRead: vi.fn().mockResolvedValue({ status: 'ok', public_key: '' }),
    markAllRead: vi.fn().mockResolvedValue({ status: 'ok' }),
  },
}));

vi.mock('../../prefetch', () => ({
  takePrefetchOrFetch: vi.fn((_key: string, fetcher: () => Promise<unknown>) => fetcher()),
}));

const CHANNEL_KEY = 'AB'.repeat(16);
const KEY = getStateKey('channel', CHANNEL_KEY);
const CHANNEL: Conversation = { type: 'channel', id: CHANNEL_KEY, name: 'Public' };

function message(id: number): Message {
  return {
    id,
    type: 'CHAN',
    conversation_key: CHANNEL_KEY,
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
}

const EMPTY: UnreadCounts = {
  counts: {},
  mentions: {},
  last_message_times: {},
  last_read_ats: {},
  first_unread_ids: {},
};

describe('Othex: hidden chat pane is not being read', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.getUnreads).mockResolvedValue(EMPTY);
    resetReadGateForTest();
    setAtLatest(KEY, true); // the open list is at the newest (not rendered here)
  });

  it('the pane shows only with no Othex page and no settings', () => {
    expect(isConversationPaneVisible(null, false)).toBe(true);
    expect(isConversationPaneVisible({ page: 'network' }, false)).toBe(false);
    expect(isConversationPaneVisible({ page: 'bot' }, false)).toBe(false);
    expect(isConversationPaneVisible(null, true)).toBe(false);
  });

  it('counts unreads and marks nothing read while an Othex page hides the chat', async () => {
    const { result, rerender } = renderHook(
      ({ visible }) => useUnreadCounts([], [], CHANNEL, visible),
      { initialProps: { visible: false } }
    );
    await act(async () => {});
    expect(api.markChannelRead).not.toHaveBeenCalled();

    // A live message in the active (hidden) conversation raises the badge.
    act(() => {
      result.current.recordMessageEvent({
        msg: message(7),
        activeConversation: true,
        isNewMessage: true,
      });
    });
    expect(result.current.unreadCounts[KEY]).toBe(1);

    // A server refresh keeps the server count and does not mark it read.
    vi.mocked(api.getUnreads).mockResolvedValue({
      ...EMPTY,
      counts: { [KEY]: 3 },
      mentions: { [KEY]: true },
    });
    await act(async () => {
      await result.current.refreshUnreads();
    });
    expect(result.current.unreadCounts[KEY]).toBe(3);
    expect(result.current.mentions[KEY]).toBe(true);
    expect(api.markChannelRead).not.toHaveBeenCalled();

    // Back on the chat: now it is read, locally and on the server.
    rerender({ visible: true });
    await act(async () => {});
    expect(result.current.unreadCounts[KEY]).toBeUndefined();
    expect(api.markChannelRead).toHaveBeenCalledWith(CHANNEL_KEY);
  });

  it('keeps upstream behavior when the chat is visible', async () => {
    const { result } = renderHook(() => useUnreadCounts([], [], CHANNEL));
    await act(async () => {});
    expect(api.markChannelRead).toHaveBeenCalledWith(CHANNEL_KEY);
    act(() => {
      result.current.recordMessageEvent({
        msg: message(8),
        activeConversation: true,
        isNewMessage: true,
      });
    });
    expect(result.current.unreadCounts[KEY]).toBeUndefined();
  });
});
