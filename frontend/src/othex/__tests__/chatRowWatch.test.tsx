import { act, cleanup, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { Contact } from '../../types';
import { ChatRow, type ChatRowProps } from '../chat/ChatRow';
import { resetWatchLineForTests, watchLineText } from '../chat/watchLine';

const IVY = '11'.repeat(32);
const ROWAN = '22'.repeat(32);

function contact(public_key: string, name: string, favorite: boolean): Contact {
  return {
    public_key,
    name,
    type: 1,
    flags: 0,
    direct_path: null,
    direct_path_len: -1,
    direct_path_hash_mode: 0,
    last_advert: null,
    lat: null,
    lon: null,
    last_seen: null,
    on_radio: false,
    favorite,
    last_contacted: null,
    last_read_at: null,
    first_seen: null,
  } as Contact;
}

function row(over: Partial<ChatRowProps>) {
  return (
    <ChatRow
      type="contact"
      name="Ivy"
      active={false}
      unreadCount={0}
      highlightUnread={false}
      isMention={false}
      notificationsEnabled={false}
      time={null}
      onSelect={() => {}}
      {...over}
    />
  );
}

describe('chat row (1.2.0)', () => {
  beforeEach(() => resetWatchLineForTests());
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it('the open chat stands out from the card', () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('offline')));
    render(row({ type: 'channel', name: 'Public', active: true }));
    const el = screen.getByTestId('chat-row');
    expect(el.className).toContain('bg-surface-3');
    expect(el.getAttribute('aria-current')).toBe('page');
  });

  it('shows the watch line on favorite rows, from one call', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({
        nodes: [
          { public_key: IVY, packets_today: 12, heard_by_today: 3 },
          { public_key: ROWAN, packets_today: 0, heard_by_today: 0 },
        ],
        quiet: 0,
      }),
    });
    vi.stubGlobal('fetch', fetchMock);
    render(
      <>
        {row({ contact: contact(IVY, 'Ivy', true) })}
        {row({ name: 'Rowan', contact: contact(ROWAN, 'Rowan', true) })}
      </>
    );
    await act(async () => {});
    const lines = screen.getAllByTestId('chat-row-watch').map((el) => el.textContent);
    expect(lines).toEqual(['12 packets today · heard by 3', 'No packets today']);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls[0][0]).toBe('./api/othex/watch');
  });

  it('a starred chat that is not on the watch list has its line too', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        ok: true,
        json: async () => ({
          nodes: [],
          chats: [{ public_key: ROWAN, packets_today: 2, heard_by_today: 1 }],
          quiet: 0,
        }),
      })
    );
    render(row({ name: 'Rowan', contact: contact(ROWAN, 'Rowan', true) }));
    await act(async () => {});
    expect(screen.getByTestId('chat-row-watch').textContent).toBe('2 packets today · heard by 1');
  });

  it('asks nothing and shows nothing for rows that are not favorites', async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal('fetch', fetchMock);
    render(row({ contact: contact(IVY, 'Ivy', false) }));
    await act(async () => {});
    expect(fetchMock).not.toHaveBeenCalled();
    expect(screen.queryByTestId('chat-row-watch')).toBeNull();
  });

  it('shows nothing when the server cannot say', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: false, json: async () => ({}) }));
    render(row({ contact: contact(IVY, 'Ivy', true) }));
    await act(async () => {});
    expect(screen.queryByTestId('chat-row-watch')).toBeNull();
  });

  it('words the line plainly', () => {
    expect(watchLineText({ packets_today: 1, heard_by_today: 0 })).toBe('1 packet today');
    expect(watchLineText({ packets_today: 4, heard_by_today: 2 })).toBe(
      '4 packets today · heard by 2'
    );
  });
});
