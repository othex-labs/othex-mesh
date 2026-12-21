/** Othex: deleted messages never chime or alert, and an Undo restore does not ding. */
import { act, renderHook } from '@testing-library/react';
import { useRef, type ReactNode } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { Channel, Message } from '../../types';
import { useWebSocket } from '../../useWebSocket';
import { isHidden, markDeleted, resetDeletedForTests } from '../deletedMessages';

const chime = vi.hoisted(() => ({
  playChime: vi.fn(() => true),
  soundAvailable: vi.fn(() => true),
}));
vi.mock('../sound/chime', async (importOriginal) => {
  const real = await importOriginal<typeof import('../sound/chime')>();
  return {
    ...real,
    playChime: chime.playChime,
    soundAvailable: chime.soundAvailable,
    installAudioUnlock: vi.fn(),
  };
});
vi.mock('../../contexts/PushSubscriptionContext', () => ({
  usePush: () => ({
    isSupported: true,
    isSubscribed: false,
    currentSubscriptionId: null,
    allSubscriptions: [],
    pushConversations: [],
    loading: false,
    subscribe: vi.fn(async () => 'sub-1'),
    unsubscribe: vi.fn(async () => {}),
  }),
  PushSubscriptionProvider: ({ children }: { children: ReactNode }) => children,
}));

import { useMessageAlerts } from '../sound/useMessageAlerts';

class MockWebSocket {
  static CONNECTING = 0;
  static OPEN = 1;
  static CLOSING = 2;
  static CLOSED = 3;
  static instances: MockWebSocket[] = [];
  url: string;
  readyState = MockWebSocket.OPEN;
  onopen: (() => void) | null = null;
  onclose: (() => void) | null = null;
  onerror: ((error: unknown) => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  constructor(url: string) {
    this.url = url;
    MockWebSocket.instances.push(this);
  }
  close(): void {
    this.readyState = MockWebSocket.CLOSED;
    this.onclose?.();
  }
  send(): void {}
}

const originalWebSocket = globalThis.WebSocket;

function fire(type: string, data: unknown): void {
  const ws = MockWebSocket.instances[MockWebSocket.instances.length - 1];
  act(() => {
    ws.onmessage?.({ data: JSON.stringify({ type, data }) });
  });
}

const nowSec = () => Math.floor(Date.now() / 1000);

function msg(over: Partial<Message> = {}): Message {
  return {
    id: 1,
    type: 'CHAN',
    conversation_key: 'a'.repeat(32),
    text: 'Alice: hello',
    sender_timestamp: nowSec(),
    received_at: nowSec(),
    paths: null,
    txt_type: 0,
    signature: null,
    sender_key: null,
    outgoing: false,
    acked: 0,
    sender_name: 'Alice',
    ...over,
  } as Message;
}

function setup() {
  const base = {
    onMessage: vi.fn(),
    othexOnMessageDeleted: vi.fn(),
    othexOnMessageRestored: vi.fn(),
  };
  renderHook(() => {
    const myNameRef = useRef<string | null>('Me');
    const blockedKeysRef = useRef<string[]>([]);
    const blockedNamesRef = useRef<string[]>([]);
    const channelsRef = useRef<Channel[]>([]);
    const handlers = useMessageAlerts(base, {
      myNameRef,
      blockedKeysRef,
      blockedNamesRef,
      channelsRef,
      contacts: [],
      isConversationNotificationsEnabled: () => false,
    });
    useWebSocket(handlers);
  });
  return base;
}

beforeEach(() => {
  window.localStorage.clear();
  resetDeletedForTests();
  chime.playChime.mockClear();
  MockWebSocket.instances = [];
  globalThis.WebSocket = MockWebSocket as unknown as typeof WebSocket;
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'visible' });
  vi.spyOn(document, 'hasFocus').mockReturnValue(true);
  vi.stubGlobal('Notification', { permission: 'default' });
});

afterEach(() => {
  globalThis.WebSocket = originalWebSocket;
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe('deleted messages stay quiet', () => {
  it('a live message still chimes (control)', () => {
    const base = setup();
    fire('message', msg({ id: 5 }));
    expect(base.onMessage).toHaveBeenCalledTimes(1);
    expect(chime.playChime).toHaveBeenCalledTimes(1);
  });

  it('a message event for a deleted id never reaches the lists or the chime', () => {
    const base = setup();
    markDeleted(7);
    fire('message', msg({ id: 7, text: 'Alice: late copy' }));
    expect(base.onMessage).not.toHaveBeenCalled();
    expect(chime.playChime).not.toHaveBeenCalled();
  });

  it('a background-tab chime still waiting stays quiet once the message is deleted', () => {
    vi.useFakeTimers();
    try {
      Object.defineProperty(document, 'visibilityState', {
        configurable: true,
        get: () => 'hidden',
      });
      vi.spyOn(document, 'hasFocus').mockReturnValue(false);
      const base = setup();
      fire('message', msg({ id: 9 }));
      fire('message', msg({ id: 10, text: 'Alice: second' }));
      expect(base.onMessage).toHaveBeenCalledTimes(2);
      markDeleted(9);
      markDeleted(10);
      act(() => {
        vi.advanceTimersByTime(10_000);
      });
      expect(chime.playChime).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });

  it('delete and Undo events go to their own handlers, never onMessage, and never ding', () => {
    const base = setup();
    // a copy of our send stored by our other radio: incoming, so a ding would be wrong
    const restored = msg({ id: 8, text: 'Me: back again', sender_name: 'Me2' });
    fire('othex_message_deleted', { message_id: 8, purge_at: 9e9 });
    expect(isHidden(8)).toBe(true);
    expect(base.othexOnMessageDeleted).toHaveBeenCalledWith(8);
    fire('othex_message_restored', { message_id: 8, message: restored });
    expect(isHidden(8)).toBe(false);
    expect(base.othexOnMessageRestored).toHaveBeenCalledWith(restored);
    expect(base.onMessage).not.toHaveBeenCalled();
    expect(chime.playChime).not.toHaveBeenCalled();
  });
});
