import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { Message } from '../../types';

const mockGetMessages = vi.fn<(...args: unknown[]) => Promise<Message[]>>();

vi.mock('../../api', () => ({
  api: { getMessages: (...args: unknown[]) => mockGetMessages(...args) },
  isAbortError: (err: unknown) => err instanceof DOMException && err.name === 'AbortError',
}));
vi.mock('../networkApi', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../networkApi')>()),
  useRadioListsLock: () => null,
}));

import { ChatHeader } from '../../components/ChatHeader';
import { SearchView } from '../../components/SearchView';
import {
  buildSearchQuery,
  groupByDay,
  mergePage,
  nextCursor,
  quoteOperatorValue,
  resetSearchStateForTest,
  searchScope,
} from '../chat/search';

const CHANNEL = {
  key: 'AB'.repeat(16),
  name: '#ridge',
  is_hashtag: true,
  on_radio: false,
  last_read_at: null,
  favorite: false,
  muted: false,
};

function hit(id: number, receivedAt: number, overrides: Partial<Message> = {}): Message {
  return {
    id,
    type: 'CHAN',
    conversation_key: CHANNEL.key,
    text: `Fern Hollow: trail note ${id}`,
    sender_timestamp: receivedAt,
    received_at: receivedAt,
    paths: null,
    txt_type: 0,
    signature: null,
    sender_key: null,
    outgoing: false,
    acked: 0,
    sender_name: 'Fern Hollow',
    ...overrides,
  };
}

async function typeQuery(text: string) {
  vi.useFakeTimers();
  await act(async () => {
    fireEvent.change(screen.getByLabelText('Search messages'), { target: { value: text } });
    vi.advanceTimersByTime(350);
  });
  vi.useRealTimers();
  await settle();
}

async function settle() {
  await act(async () => {
    await new Promise((r) => setTimeout(r, 0));
  });
}

const props = {
  contacts: [],
  channels: [CHANNEL],
  onNavigateToMessage: vi.fn(),
};

beforeEach(() => {
  mockGetMessages.mockReset();
  resetSearchStateForTest();
});
afterEach(() => vi.useRealTimers());

describe('search helpers', () => {
  it('groups newest-first hits by day', () => {
    const now = new Date(2026, 11, 20, 12, 0);
    const today = new Date(2026, 11, 20, 9, 0).getTime() / 1000;
    const yesterday = new Date(2026, 11, 19, 22, 0).getTime() / 1000;
    const older = new Date(2026, 10, 3, 8, 0).getTime() / 1000;
    const groups = groupByDay(
      [
        { id: 4, received_at: today + 60 },
        { id: 3, received_at: today },
        { id: 2, received_at: yesterday },
        { id: 1, received_at: older },
      ],
      now
    );
    expect(groups.map((g) => g.label)).toEqual(['Today', 'Yesterday', 'Tue, Nov 3']);
    expect(groups[0].items.map((h) => h.id)).toEqual([4, 3]);
  });

  it('builds the From operator and the In scope', () => {
    expect(quoteOperatorValue('Fern')).toBe('Fern');
    expect(quoteOperatorValue('Fern Hollow')).toBe('"Fern Hollow"');
    expect(quoteOperatorValue('say "hi"')).toBe('"say \\"hi\\""');
    expect(buildSearchQuery(' trail ', '')).toBe('trail');
    expect(buildSearchQuery('trail', 'Fern Hollow')).toBe('trail user:"Fern Hollow"');
    expect(buildSearchQuery('', 'Fern')).toBe('user:Fern');
    expect(searchScope('')).toEqual({});
    expect(searchScope(`channel:${CHANNEL.key}`)).toEqual({
      type: 'CHAN',
      conversation_key: CHANNEL.key,
    });
    expect(searchScope('contact:abc')).toEqual({ type: 'PRIV', conversation_key: 'abc' });
  });

  it('pages by the oldest hit and never repeats one', () => {
    expect(nextCursor([])).toBeNull();
    expect(
      nextCursor([
        { id: 9, received_at: 200 },
        { id: 7, received_at: 100 },
      ])
    ).toEqual({ before: 100, before_id: 7 });
    expect(mergePage([{ id: 1 }, { id: 2 }], [{ id: 2 }, { id: 3 }]).map((h) => h.id)).toEqual([
      1, 2, 3,
    ]);
  });
});

describe('SearchView', () => {
  it('loads the next page by cursor, not offset', async () => {
    const page = Array.from({ length: 50 }, (_, i) => hit(100 - i, 2_000_000 - i * 60));
    mockGetMessages.mockResolvedValueOnce(page).mockResolvedValueOnce([hit(1, 1_000_000)]);
    render(<SearchView {...props} />);
    await typeQuery('trail');
    fireEvent.click(screen.getByText('Load more results'));
    await settle();
    const second = mockGetMessages.mock.calls[1][0] as Record<string, unknown>;
    expect(second).toMatchObject({ q: 'trail', before: page[49].received_at, before_id: 51 });
    expect(second).not.toHaveProperty('offset');
    expect(screen.getAllByTestId('search-result')).toHaveLength(51);
  });

  it('shows an error with Retry, and Retry searches again', async () => {
    mockGetMessages
      .mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValueOnce([hit(5, 1_900_000)]);
    vi.spyOn(console, 'error').mockImplementation(() => {});
    render(<SearchView {...props} />);
    await typeQuery('trail');
    expect(screen.getByRole('alert')).toHaveTextContent(/did not finish/);
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    await settle();
    expect(mockGetMessages).toHaveBeenCalledTimes(2);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.getByTestId('search-result')).toHaveTextContent('trail note 5');
  });

  it('sends the In and From filters with the search', async () => {
    mockGetMessages.mockResolvedValue([]);
    render(
      <SearchView
        {...props}
        contacts={[
          {
            public_key: 'cd'.repeat(32),
            name: 'Fern Hollow',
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
            favorite: false,
            last_contacted: null,
            first_seen: null,
            last_read_at: null,
          },
        ]}
      />
    );
    await typeQuery('trail');
    fireEvent.change(screen.getByLabelText('Search in'), {
      target: { value: `channel:${CHANNEL.key}` },
    });
    fireEvent.change(screen.getByLabelText('Search from'), { target: { value: 'Fern Hollow' } });
    await settle();
    expect(mockGetMessages).toHaveBeenLastCalledWith(
      expect.objectContaining({
        q: 'trail user:"Fern Hollow"',
        type: 'CHAN',
        conversation_key: CHANNEL.key,
      }),
      expect.any(AbortSignal)
    );
  });

  it('groups results under day headings', async () => {
    const now = Date.now() / 1000;
    mockGetMessages.mockResolvedValue([hit(2, now - 30), hit(1, now - 3 * 86_400)]);
    render(<SearchView {...props} />);
    await typeQuery('trail');
    const headings = screen.getAllByRole('heading', { level: 3 }).map((h) => h.textContent);
    expect(headings[0]).toBe('Today');
    expect(headings).toHaveLength(2);
  });

  it('comes back to the same results after opening one', async () => {
    mockGetMessages.mockResolvedValue([hit(8, 1_900_000), hit(7, 1_800_000)]);
    const onNavigate = vi.fn();
    const first = render(<SearchView {...props} onNavigateToMessage={onNavigate} />);
    await typeQuery('trail');
    fireEvent.click(screen.getAllByTestId('search-result')[1]);
    expect(onNavigate).toHaveBeenCalledWith(expect.objectContaining({ id: 7 }));
    first.unmount();

    // The opened conversation offers the way back.
    const onBack = vi.fn();
    const header = render(
      <ChatHeader
        conversation={{ type: 'channel', id: CHANNEL.key, name: '#ridge' }}
        contacts={[]}
        channels={[CHANNEL]}
        config={null}
        notificationsSupported={false}
        notificationsEnabled={false}
        notificationsPermission="default"
        onTrace={vi.fn()}
        onPathDiscovery={vi.fn()}
        onToggleNotifications={vi.fn()}
        onToggleFavorite={vi.fn()}
        onDeleteChannel={vi.fn()}
        onDeleteContact={vi.fn()}
        onBackToSearch={onBack}
      />
    );
    fireEvent.click(screen.getByRole('button', { name: 'Back to search results' }));
    expect(onBack).toHaveBeenCalled();
    header.unmount();

    mockGetMessages.mockClear();
    render(<SearchView {...props} />);
    await settle();
    expect(screen.getByLabelText('Search messages')).toHaveValue('trail');
    expect(screen.getAllByTestId('search-result')).toHaveLength(2);
    expect(mockGetMessages).not.toHaveBeenCalled();
  });

  it('hides the way back on other conversations', () => {
    render(
      <ChatHeader
        conversation={{ type: 'channel', id: CHANNEL.key, name: '#ridge' }}
        contacts={[]}
        channels={[CHANNEL]}
        config={null}
        notificationsSupported={false}
        notificationsEnabled={false}
        notificationsPermission="default"
        onTrace={vi.fn()}
        onPathDiscovery={vi.fn()}
        onToggleNotifications={vi.fn()}
        onToggleFavorite={vi.fn()}
        onDeleteChannel={vi.fn()}
        onDeleteContact={vi.fn()}
        onBackToSearch={vi.fn()}
      />
    );
    expect(screen.queryByRole('button', { name: 'Back to search results' })).toBeNull();
  });
});
