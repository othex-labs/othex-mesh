import { act, render, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { api } from '../../api';
import { useUnreadCounts } from '../../hooks/useUnreadCounts';
import { MessageList } from '../../components/MessageList';
import { handleOthexChatEvent } from '../chat/chatEvents';
import { isAtLatest, resetReadGateForTest, setAtLatest } from '../chat/readGate';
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

vi.mock('../../components/ui/sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn() },
}));
vi.mock('../RadioPicker', () => ({ RadioPicker: () => null }));
vi.mock('../HeardBy', () => ({ HeardBy: () => null }));

vi.mock('../../prefetch', () => ({
  takePrefetchOrFetch: vi.fn((_key: string, fetcher: () => Promise<unknown>) => fetcher()),
}));

const A = 'AB'.repeat(16);
const B = 'CD'.repeat(16);
const KEY_A = getStateKey('channel', A);
const KEY_B = getStateKey('channel', B);
const CHANNEL_A: Conversation = { type: 'channel', id: A, name: 'Trail' };
const CHANNEL_B: Conversation = { type: 'channel', id: B, name: 'Ridge' };

function message(id: number, key = A): Message {
  return {
    id,
    type: 'CHAN',
    conversation_key: key,
    text: 'Rowan Vale: hello',
    sender_timestamp: 1700000000,
    received_at: 1700000001,
    paths: null,
    txt_type: 0,
    signature: null,
    sender_key: null,
    outgoing: false,
    acked: 0,
    sender_name: 'Rowan Vale',
  };
}

function unreads(counts: Record<string, number>): UnreadCounts {
  return {
    counts,
    mentions: {},
    last_message_times: {},
    last_read_ats: {},
    first_unread_ids: {},
  };
}

let hidden = false;
let focused = true;
function setPage(next: { hidden?: boolean; focused?: boolean }) {
  hidden = next.hidden ?? hidden;
  focused = next.focused ?? focused;
  act(() => {
    document.dispatchEvent(new Event('visibilitychange'));
    window.dispatchEvent(new Event(focused ? 'focus' : 'blur'));
  });
}

describe('Othex read state', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    hidden = false;
    focused = true;
    vi.spyOn(document, 'visibilityState', 'get').mockImplementation(() =>
      hidden ? 'hidden' : 'visible'
    );
    vi.spyOn(document, 'hasFocus').mockImplementation(() => focused);
    resetReadGateForTest();
    // The open list reports it is at the newest (MessageList is not rendered here).
    setAtLatest(KEY_A, true);
    setAtLatest(KEY_B, true);
    vi.mocked(api.getUnreads).mockResolvedValue(unreads({}));
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.useRealTimers();
  });

  it('marks read only while the tab is visible, focused and at the newest', async () => {
    setPage({ hidden: true });
    const { result } = renderHook(() => useUnreadCounts([], [], CHANNEL_A));
    await act(async () => {});
    expect(api.markChannelRead).not.toHaveBeenCalled();

    act(() =>
      result.current.recordMessageEvent({
        msg: message(5),
        activeConversation: true,
        isNewMessage: true,
      })
    );
    expect(result.current.unreadCounts[KEY_A]).toBe(1);

    // Visible but not focused: still unread.
    setPage({ hidden: false, focused: false });
    expect(api.markChannelRead).not.toHaveBeenCalled();

    // Focused, but scrolled up in history: still unread.
    act(() => setAtLatest(KEY_A, false));
    setPage({ focused: true });
    expect(api.markChannelRead).not.toHaveBeenCalled();
    expect(result.current.unreadCounts[KEY_A]).toBe(1);

    // Back at the newest messages: now it is read.
    act(() => setAtLatest(KEY_A, true));
    expect(api.markChannelRead).toHaveBeenCalledWith(A);
    expect(result.current.unreadCounts[KEY_A]).toBeUndefined();
  });

  it('a message arriving while read is marked on the server once, shortly after', async () => {
    const { result } = renderHook(() => useUnreadCounts([], [], CHANNEL_A));
    await act(async () => {});
    vi.mocked(api.markChannelRead).mockClear();
    vi.useFakeTimers();
    act(() => {
      result.current.recordMessageEvent({
        msg: message(6),
        activeConversation: true,
        isNewMessage: true,
      });
      result.current.recordMessageEvent({
        msg: message(7),
        activeConversation: true,
        isNewMessage: true,
      });
    });
    expect(result.current.unreadCounts[KEY_A]).toBeUndefined();
    expect(api.markChannelRead).not.toHaveBeenCalled();
    act(() => vi.advanceTimersByTime(1600));
    expect(api.markChannelRead).toHaveBeenCalledTimes(1);
  });

  it('applies read-state broadcasts from other devices', async () => {
    vi.mocked(api.getUnreads).mockResolvedValue(unreads({ [KEY_B]: 3 }));
    const { result } = renderHook(() => useUnreadCounts([], [], CHANNEL_A));
    await act(async () => {});
    expect(result.current.unreadCounts[KEY_B]).toBe(3);

    act(() => {
      expect(
        handleOthexChatEvent('othex_read_state', { type: 'channel', key: B, last_read_at: 1234 })
      ).toBe(true);
    });
    expect(result.current.unreadCounts[KEY_B]).toBeUndefined();
    expect(result.current.unreadLastReadAts[KEY_B]).toBe(1234);

    vi.mocked(api.getUnreads).mockResolvedValue(unreads({ [KEY_B]: 1 }));
    await act(async () => {
      handleOthexChatEvent('othex_read_state', { type: 'all', key: null, last_read_at: 2000 });
    });
    expect(result.current.unreadCounts[KEY_B]).toBe(1);
    expect(handleOthexChatEvent('something_else', {})).toBe(false);
  });

  it('mark all read puts the counts back when the write fails', async () => {
    vi.mocked(api.getUnreads).mockResolvedValue(unreads({ [KEY_B]: 2 }));
    vi.mocked(api.markAllRead).mockRejectedValueOnce(new Error('offline'));
    vi.spyOn(console, 'error').mockImplementation(() => {});
    const { result } = renderHook(() => useUnreadCounts([], [], CHANNEL_A));
    await act(async () => {});
    expect(result.current.unreadCounts[KEY_B]).toBe(2);
    await act(async () => {
      result.current.markAllRead();
    });
    expect(result.current.unreadCounts[KEY_B]).toBe(2);
  });

  it('the gate starts closed: opening a chat marks nothing read until the list is at the newest', async () => {
    resetReadGateForTest();
    vi.mocked(api.getUnreads).mockResolvedValue(unreads({ [KEY_A]: 20 }));
    const { result } = renderHook(() => useUnreadCounts([], [], CHANNEL_A));
    await act(async () => {});
    expect(api.markChannelRead).not.toHaveBeenCalled();
    act(() =>
      result.current.recordMessageEvent({
        msg: message(9),
        activeConversation: true,
        isNewMessage: true,
      })
    );
    expect(api.markChannelRead).not.toHaveBeenCalled();

    act(() => setAtLatest(KEY_A, true));
    expect(api.markChannelRead).toHaveBeenCalledWith(A);
  });

  it('the message list opens the gate only when loaded at the newest, not at an old search result', () => {
    resetReadGateForTest();
    const props = {
      messages: [message(1), message(2)],
      contacts: [],
      othexReadKey: KEY_A,
    };
    const { rerender, unmount } = render(<MessageList {...props} loading={true} />);
    expect(isAtLatest(KEY_A)).toBe(false);

    // Jumped to an old message: newer ones exist past the window.
    rerender(<MessageList {...props} loading={false} hasNewerMessages targetMessageId={1} />);
    expect(isAtLatest(KEY_A)).toBe(false);
    rerender(<MessageList {...props} loading={false} hasNewerMessages />);
    expect(isAtLatest(KEY_A)).toBe(false);

    // Back at the newest page.
    rerender(<MessageList {...props} loading={false} />);
    expect(isAtLatest(KEY_A)).toBe(true);

    // Leaving closes it again.
    unmount();
    expect(isAtLatest(KEY_A)).toBe(false);
  });

  it('a delayed read update marks the conversation the message arrived in, sent on leaving', async () => {
    const { result, rerender } = renderHook(({ conv }) => useUnreadCounts([], [], conv), {
      initialProps: { conv: CHANNEL_A },
    });
    await act(async () => {});
    vi.mocked(api.markChannelRead).mockClear();
    vi.useFakeTimers();
    act(() =>
      result.current.recordMessageEvent({
        msg: message(10),
        activeConversation: true,
        isNewMessage: true,
      })
    );
    expect(api.markChannelRead).not.toHaveBeenCalled();

    rerender({ conv: CHANNEL_B });
    expect(vi.mocked(api.markChannelRead).mock.calls.map((c) => c[0])).toContain(A);
    vi.mocked(api.markChannelRead).mockClear();
    act(() => vi.advanceTimersByTime(1600));
    // Nothing left over that would mark B on A's behalf.
    expect(api.markChannelRead).not.toHaveBeenCalled();
  });
});
