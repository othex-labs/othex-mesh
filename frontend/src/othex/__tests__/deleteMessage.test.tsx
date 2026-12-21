import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { MessageList } from '../../components/MessageList';
import type { Message } from '../../types';
import { toast } from '../../components/ui/sonner';
import {
  DELETED_TOAST,
  applyDeletedEvent,
  isHidden,
  isOwnMessage,
  markDeleted,
  markRestored,
  resetDeletedForTests,
  restoreMessage,
  deleteMessage,
  syncDeleted,
} from '../deletedMessages';
import { othexRestoreFits } from '../../hooks/useConversationMessages';
import { setRadiosState, type OthexRadiosState } from '../radioChoice';

vi.mock('../../components/ui/sonner', () => ({
  toast: Object.assign(vi.fn(), { success: vi.fn(), error: vi.fn() }),
}));
vi.mock('../RadioPicker', () => ({ RadioPicker: () => null }));
vi.mock('../HeardBy', () => ({ HeardBy: () => null }));

const CHAN = 'C3B889530D4F02DB5662EA13C417F530';
const OTHER_KEY = 'f1'.repeat(32);

function msg(overrides: Partial<Message> = {}): Message {
  return {
    id: 1,
    type: 'CHAN',
    conversation_key: CHAN,
    text: 'Alice: hello world',
    sender_timestamp: 1700000000,
    received_at: 1700000001,
    paths: null,
    txt_type: 0,
    signature: null,
    sender_key: null,
    outgoing: false,
    acked: 0,
    sender_name: 'Alice',
    ...overrides,
  };
}

function radios(): OthexRadiosState {
  const radio = (id: number, name: string, pubkey: string, is_primary: boolean) => ({
    id,
    label: name,
    transport: 'tcp' as const,
    address: '127.0.0.1',
    port: 5000 + id,
    pubkey,
    name,
    last_seen: null,
    enabled: true,
    is_primary,
    online: true,
    connecting: false,
    last_error: null,
    name_matches_profile: true,
  });
  return {
    profile: { name: 'Me' } as OthexRadiosState['profile'],
    radios: [radio(1, 'Me', 'ee'.repeat(32), true), radio(2, 'Me', OTHER_KEY, false)],
    read_only: false,
    note: '',
  };
}

function jsonResponse(body: unknown, status = 200) {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
  } as Response;
}

const list = (messages: Message[]) => (
  <MessageList messages={messages} contacts={[]} loading={false} othexOnReply={vi.fn()} />
);

const messages = () => [
  msg({ id: 1, text: 'Alice: hi', received_at: 1 }),
  msg({ id: 2, text: 'Me: mine', received_at: 2, outgoing: true, sender_name: null }),
  // our second radio heard our own send and stored it as received (its key proves it)
  msg({ id: 3, text: 'Me: echo copy', received_at: 3, sender_name: 'Me', sender_key: OTHER_KEY }),
  // someone else using our name: not ours
  msg({ id: 5, text: 'Me: impostor', received_at: 4, sender_name: 'Me' }),
];

beforeEach(() => {
  resetDeletedForTests();
  setRadiosState(radios());
  vi.mocked(toast).mockClear();
  vi.mocked(toast.error).mockClear();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('delete own sent messages', () => {
  it('shows Delete only on our own messages', () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse(radios())));
    render(list(messages()));
    const buttons = screen.getAllByRole('button', { name: 'Delete from your archive' });
    expect(buttons).toHaveLength(2);
    // 44px tap target
    for (const b of buttons) expect(b.className).toMatch(/\bh-11\b.*\bw-11\b/);
  });

  it('shows no Delete on messages from others', () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse(radios())));
    render(
      list([msg({ id: 1, text: 'Alice: hi' }), msg({ id: 4, text: 'Bob: yo', sender_name: 'Bob' })])
    );
    expect(document.querySelector('[data-othex-delete]')).toBeNull();
  });

  it('hides at once, says it cannot be unsent, and Undo brings it back', async () => {
    const fetchMock = vi.fn((url: string, init?: RequestInit) => {
      if (url === './api/othex/messages/2' && init?.method === 'DELETE')
        return Promise.resolve(jsonResponse({ message_id: 2, purge_at: 9e9 }));
      if (url === './api/othex/messages/2/restore')
        return Promise.resolve(jsonResponse({ message_id: 2, message: messages()[1] }));
      return Promise.resolve(jsonResponse(radios()));
    });
    vi.stubGlobal('fetch', fetchMock);
    render(list(messages()));
    expect(screen.getByText('mine')).toBeInTheDocument();

    const [own] = screen.getAllByRole('button', { name: 'Delete from your archive' });
    await act(async () => {
      fireEvent.click(own);
    });
    expect(screen.queryByText('mine')).toBeNull();
    expect(fetchMock).toHaveBeenCalledWith(
      './api/othex/messages/2',
      expect.objectContaining({ method: 'DELETE' })
    );
    expect(toast).toHaveBeenCalledTimes(1);
    const [text, opts] = vi.mocked(toast).mock.calls[0] as unknown as [
      string,
      { duration: number; action: { label: string; onClick: () => void } },
    ];
    expect(text).toBe(DELETED_TOAST);
    expect(text).toBe(
      "Removed from your archive. It already went out on the mesh and can't be unsent."
    );
    expect(opts.duration).toBe(10000);
    expect(opts.action.label).toBe('Undo');

    await act(async () => {
      opts.action.onClick();
    });
    expect(screen.getByText('mine')).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith(
      './api/othex/messages/2/restore',
      expect.objectContaining({ method: 'POST' })
    );
  });

  it('shows the message again when the server refuses', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn((_url: string, init?: RequestInit) =>
        Promise.resolve(
          init?.method === 'DELETE'
            ? jsonResponse({ detail: 'Only your own sent messages can be deleted.' }, 403)
            : jsonResponse(radios())
        )
      )
    );
    render(list(messages()));
    const [own] = screen.getAllByRole('button', { name: 'Delete from your archive' });
    await act(async () => {
      fireEvent.click(own);
    });
    expect(screen.getByText('mine')).toBeInTheDocument();
    expect(toast.error).toHaveBeenCalledWith('Could not delete the message', {
      description: 'Only your own sent messages can be deleted.',
    });
    expect(toast).not.toHaveBeenCalled();
  });

  it('removes and restores live from websocket events (another device)', () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse(radios())));
    render(list(messages()));
    act(() => {
      applyDeletedEvent('othex_message_deleted', { message_id: 3, purge_at: 9e9 });
    });
    expect(screen.queryByText('echo copy')).toBeNull();
    expect(screen.getByText('mine')).toBeInTheDocument();
    act(() => {
      applyDeletedEvent('othex_message_restored', { message_id: 3, message: messages()[2] });
    });
    expect(screen.getByText('echo copy')).toBeInTheDocument();
  });

  it('resyncs after a reconnect: restored elsewhere shows, purged stays hidden', async () => {
    markDeleted(10, 2000); // purge time passed: gone for good on the server
    markDeleted(11, 9e9); // still in the undo window, but no longer listed: restored
    markDeleted(13, 9e9); // purged early (listed in the purge log)
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        jsonResponse({
          ids: [12],
          purge_at: { '12': 90000 },
          purged: [13, 14],
          purge_after_seconds: 86400,
          now: 3000,
        })
      )
    );
    await syncDeleted();
    await waitFor(() => expect(isHidden(12)).toBe(true));
    expect(isHidden(10)).toBe(true);
    expect(isHidden(11)).toBe(false);
    expect(isHidden(13)).toBe(true);
    expect(isHidden(14)).toBe(true);
  });

  it('a sync reply older than a local change does not undo it', async () => {
    let answer: (r: Response) => void = () => {};
    vi.stubGlobal(
      'fetch',
      vi.fn(() => new Promise<Response>((resolve) => (answer = resolve)))
    );
    markDeleted(20, 9e9);
    const sync = syncDeleted();
    markDeleted(21, 9e9); // deleted while the list was on its way
    markRestored(20); // and 20 was undone meanwhile
    answer(jsonResponse({ ids: [20], purge_at: {}, purged: [], now: 1 }));
    await sync;
    expect(isHidden(21)).toBe(true);
    expect(isHidden(20)).toBe(false);
  });

  it('a failed delete does not override a newer Undo', async () => {
    let answer: (r: Response) => void = () => {};
    vi.stubGlobal(
      'fetch',
      vi.fn(() => new Promise<Response>((resolve) => (answer = resolve)))
    );
    const del = deleteMessage(30);
    expect(isHidden(30)).toBe(true);
    markDeleted(30, 9e9); // live event from another device: newer than our call
    answer(jsonResponse({ detail: 'busy' }, 503));
    await expect(del).rejects.toThrow('busy');
    expect(isHidden(30)).toBe(true);
  });

  it('Undo counts "not deleted" (409) as done, and re-hides on other refusals', async () => {
    markDeleted(40, 9e9);
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(jsonResponse({ detail: 'x' }, 409)));
    await expect(restoreMessage(40)).resolves.toBeNull();
    expect(isHidden(40)).toBe(false);
    markDeleted(41, 9e9);
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(jsonResponse({ detail: 'The undo window has passed.' }, 410))
    );
    await expect(restoreMessage(41)).rejects.toThrow('The undo window has passed.');
    expect(isHidden(41)).toBe(true);
  });

  it('a restored message goes back only inside the loaded range', () => {
    const loaded = [msg({ id: 50, received_at: 50 }), msg({ id: 60, received_at: 60 })];
    const inside = msg({ id: 55, received_at: 55 });
    const older = msg({ id: 40, received_at: 40 });
    expect(othexRestoreFits(inside, loaded, true)).toBe(true);
    // older than everything loaded while older pages exist: comes back with that page
    expect(othexRestoreFits(older, loaded, true)).toBe(false);
    // the whole conversation is loaded: always fits
    expect(othexRestoreFits(older, loaded, false)).toBe(true);
    // nothing cached for that conversation: it loads when opened
    expect(othexRestoreFits(inside, undefined, true)).toBe(false);
  });

  it('own-message rules match the server', () => {
    const state = radios();
    expect(isOwnMessage(msg({ outgoing: true }), state)).toBe(true);
    // a name alone never counts: anyone can use it on a channel
    expect(isOwnMessage(msg({ sender_name: 'Me' }), state)).toBe(false);
    expect(isOwnMessage(msg({ sender_name: 'Alice' }), state)).toBe(false);
    expect(isOwnMessage(msg({ sender_key: OTHER_KEY, sender_name: 'x' }), state)).toBe(true);
    expect(isOwnMessage(msg({ sender_key: 'ab'.repeat(32), sender_name: 'Me' }), state)).toBe(
      false
    );
    expect(
      isOwnMessage(
        msg({ type: 'PRIV', conversation_key: 'cd'.repeat(32), sender_name: null }),
        state
      )
    ).toBe(false);
    expect(
      isOwnMessage(msg({ type: 'PRIV', conversation_key: OTHER_KEY, sender_name: null }), state)
    ).toBe(true);
    expect(isOwnMessage(msg({ sender_name: 'Me' }), null)).toBe(false);
  });
});
