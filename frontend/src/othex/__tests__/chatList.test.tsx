import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { Sidebar } from '../../components/Sidebar';
import type { Channel, Contact, Message } from '../../types';
import { getStateKey } from '../../utils/conversationState';
import { LONG_PRESS_MS, chatTime, previewLine, type ChatActionHandlers } from '../chat/ChatRow';
import { draftKey, resetDraftsForTest, saveDraft } from '../chat/drafts';
import {
  notePreview,
  resetPreviewsForTest,
  syncPreviews,
  usePreviews,
  type ChatPreview,
} from '../chat/previews';
import { restoreTimeLeft } from '../chat/RecentlyDeleted';
import { resetDeletedForTests } from '../deletedMessages';

vi.mock('../../components/ui/sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), message: vi.fn() },
}));

const PUBLIC = '8B3387E9C5CDEA6AC9E5EDBAA115CD72';
const RIDGE = 'BB'.repeat(16);
const TRAIL = 'CC'.repeat(16);
const IVY = '11'.repeat(32);
const ROWAN = '22'.repeat(32);
const RELAY = '33'.repeat(32);

function channel(key: string, name: string, over: Partial<Channel> = {}): Channel {
  return {
    key,
    name,
    is_hashtag: false,
    on_radio: false,
    last_read_at: null,
    favorite: false,
    muted: false,
    ...over,
  };
}

function contact(public_key: string, name: string, over: Partial<Contact> = {}): Contact {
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
    favorite: false,
    last_contacted: null,
    last_read_at: null,
    first_seen: null,
    ...over,
  };
}

function preview(over: Partial<ChatPreview>): ChatPreview {
  return {
    id: 1,
    type: 'CHAN',
    text: '',
    outgoing: false,
    sender_name: null,
    received_at: 100,
    ...over,
  };
}

function setSmallScreen(small: boolean) {
  Object.defineProperty(window, 'matchMedia', {
    configurable: true,
    writable: true,
    value: (query: string) => ({
      matches: small && query.includes('max-width: 767px'),
      media: query,
      onchange: null,
      addListener: () => {},
      removeListener: () => {},
      addEventListener: () => {},
      removeEventListener: () => {},
      dispatchEvent: () => false,
    }),
  });
}

function actions(): ChatActionHandlers {
  return {
    onMarkRead: vi.fn(),
    onToggleFavorite: vi.fn(),
    onToggleMute: vi.fn(),
    onDeleteChannel: vi.fn(),
    onDeleteContact: vi.fn(),
  };
}

const NOW = 1_800_000_000; // seconds

function renderList(over: { chatActions?: ChatActionHandlers; onSelect?: () => void } = {}) {
  const onSelectConversation = over.onSelect ?? vi.fn();
  render(
    <Sidebar
      contacts={[
        contact(IVY, 'Ivy Moss'),
        contact(ROWAN, 'Rowan Vale'),
        contact(RELAY, 'Hilltop Relay', { type: 2 }),
      ]}
      channels={[
        channel(PUBLIC, 'Public'),
        channel(RIDGE, '#ridge', { favorite: true }),
        channel(TRAIL, '#trail'),
      ]}
      activeConversation={null}
      onSelectConversation={onSelectConversation}
      onNewMessage={vi.fn()}
      lastMessageTimes={{
        [getStateKey('channel', PUBLIC)]: NOW - 600,
        [getStateKey('channel', TRAIL)]: NOW - 60,
        [getStateKey('contact', IVY)]: NOW - 30,
        [getStateKey('contact', ROWAN)]: NOW - 3000,
      }}
      unreadCounts={{ [getStateKey('contact', IVY)]: 2 }}
      mentions={{}}
      showCracker={false}
      crackerRunning={false}
      onToggleCracker={vi.fn()}
      onMarkAllRead={vi.fn()}
      othexChatActions={over.chatActions}
    />
  );
  return { onSelectConversation };
}

// Othex: one sidebar section is open at a time; open the one a check needs.
function openSection(title: string) {
  const btn = screen.getByRole('button', { name: title });
  if (btn.getAttribute('aria-expanded') !== 'true') fireEvent.click(btn);
}

describe('chat list words', () => {
  it('shows the time today, then Yesterday, a weekday, a date', () => {
    const now = new Date(2026, 11, 18, 15, 0); // a Friday
    const at = (d: Date) => d.getTime() / 1000;
    expect(chatTime(at(new Date(2026, 11, 18, 9, 5)), now)).toBe('09:05');
    expect(chatTime(at(new Date(2026, 11, 17, 22, 0)), now)).toBe('Yesterday');
    expect(chatTime(at(new Date(2026, 11, 15, 8, 0)), now)).toBe('Tue');
    expect(chatTime(at(new Date(2026, 11, 1, 8, 0)), now)).toBe('Dec 1');
    expect(chatTime(at(new Date(2025, 10, 3, 8, 0)), now)).toBe('Nov 3, 2025');
  });

  it('builds the preview line: draft first, then You, the sender, or the text', () => {
    const p = preview({ text: 'Ivy Moss: on the  ridge\nnow', sender_name: 'Ivy Moss' });
    expect(previewLine(p, null)).toEqual({ kind: 'message', text: 'Ivy Moss: on the ridge now' });
    expect(previewLine(p, '  half typed ')).toEqual({ kind: 'draft', text: 'half typed' });
    expect(previewLine({ ...p, text: 'Me: heading out', outgoing: true }, null)?.text).toBe(
      'You: heading out'
    );
    expect(previewLine(preview({ type: 'PRIV', text: 'see you at 6' }), null)?.text).toBe(
      'see you at 6'
    );
    expect(previewLine(preview({ type: 'PRIV', text: 'ok', outgoing: true }), '   ')?.text).toBe(
      'You: ok'
    );
    expect(previewLine(null, null)).toBeNull();
  });

  it('counts the restore time left', () => {
    expect(restoreTimeLeft(1000 + 23.5 * 3600, 1000)).toBe('Restore within 23 h');
    expect(restoreTimeLeft(1000 + 40 * 60, 1000)).toBe('Restore within 40 min');
    expect(restoreTimeLeft(1030, 1000)).toBe('Restore ends soon');
  });
});

describe('preview store', () => {
  beforeEach(() => {
    resetPreviewsForTest();
    resetDeletedForTests();
  });
  afterEach(() => vi.unstubAllGlobals());

  function Probe() {
    const all = usePreviews();
    return <span data-testid="probe">{all[getStateKey('channel', RIDGE)]?.text ?? ''}</span>;
  }

  it('keeps the newest message of each conversation', () => {
    render(<Probe />);
    const base = { type: 'CHAN', conversation_key: RIDGE, outgoing: false, acked: 0 };
    act(() => notePreview({ ...base, id: 5, text: 'A: newer', received_at: 200 } as Message));
    act(() => notePreview({ ...base, id: 4, text: 'A: older', received_at: 100 } as Message));
    expect(screen.getByTestId('probe').textContent).toBe('A: newer');
  });

  it('a reload keeps a message that came in while it was out', async () => {
    const key = getStateKey('channel', RIDGE);
    let answer: (v: unknown) => void = () => {};
    vi.stubGlobal('fetch', vi.fn().mockReturnValue(new Promise((r) => (answer = r))));
    render(<Probe />);
    let done: Promise<void> = Promise.resolve();
    act(() => {
      done = syncPreviews();
    });
    const base = { type: 'CHAN', conversation_key: RIDGE, outgoing: false, acked: 0 };
    act(() => notePreview({ ...base, id: 9, text: 'A: live', received_at: 300 } as Message));
    await act(async () => {
      answer({
        ok: true,
        json: async () => ({
          previews: {
            [key]: preview({ id: 8, text: 'A: from server', received_at: 250 }),
            [getStateKey('contact', IVY)]: preview({ id: 3, type: 'PRIV', text: 'hello' }),
          },
        }),
      });
      await done;
    });
    expect(screen.getByTestId('probe').textContent).toBe('A: live');
  });

  it('a reload after blocking a sender drops their newer line (Othex)', async () => {
    const key = getStateKey('channel', RIDGE);
    const base = { type: 'CHAN', conversation_key: RIDGE, outgoing: false, acked: 0 };
    act(() => notePreview({ ...base, id: 9, text: 'Alice: hi', received_at: 300 } as Message));
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        ok: true,
        json: async () => ({
          previews: { [key]: preview({ id: 8, text: 'Bob: earlier', received_at: 250 }) },
        }),
      })
    );
    render(<Probe />);
    await act(async () => syncPreviews());
    expect(screen.getByTestId('probe').textContent).toBe('Bob: earlier');
  });

  it('a reload asked for while one is out runs again after it', async () => {
    const key = getStateKey('channel', RIDGE);
    const answers = [
      preview({ id: 9, text: 'Alice: hi', received_at: 300 }),
      preview({ id: 8, text: 'Bob: earlier', received_at: 250 }),
    ];
    const fetchMock = vi.fn().mockImplementation(async () => {
      const p = answers.shift();
      return { ok: true, json: async () => ({ previews: { [key]: p } }) };
    });
    vi.stubGlobal('fetch', fetchMock);
    render(<Probe />);
    await act(async () => {
      const first = syncPreviews();
      const second = syncPreviews(); // e.g. a block made while the first was out
      await Promise.all([first, second]);
    });
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(screen.getByTestId('probe').textContent).toBe('Bob: earlier');
  });
});

describe('chat list on small screens', () => {
  const original = window.matchMedia;
  beforeEach(() => {
    localStorage.clear();
    resetDraftsForTest();
    resetPreviewsForTest();
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(NOW * 1000);
  });
  afterEach(() => {
    vi.useRealTimers();
    Object.defineProperty(window, 'matchMedia', {
      configurable: true,
      writable: true,
      value: original,
    });
  });

  function sectionHeaders(): string[] {
    return screen
      .getAllByRole('button')
      .filter((b) => b.hasAttribute('aria-expanded'))
      .map((b) => b.getAttribute('aria-label') || b.textContent || '');
  }

  it('shows the same sections as the wide sidebar, one open at a time', () => {
    setSmallScreen(false);
    renderList();
    const wide = sectionHeaders();
    cleanup();
    setSmallScreen(true);
    renderList();
    const small = sectionHeaders();
    expect(small).toEqual(wide);
    for (const title of ['Favorites', 'Channels', 'Contacts', 'Repeaters', 'Tools']) {
      expect(screen.getByRole('button', { name: title })).toBeInTheDocument();
    }
    expect(screen.queryByRole('heading', { name: 'Unread' })).toBeNull();
    expect(screen.queryByRole('heading', { name: 'Recent' })).toBeNull();
    openSection('Tools');
    expect(screen.getByText('Packets')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Channels' })).toHaveAttribute(
      'aria-expanded',
      'false'
    );
  });

  it('opens one folded section at a time: Repeaters then Tools leaves only Tools open', () => {
    setSmallScreen(true);
    renderList();
    const repeaters = screen.getByRole('button', { name: 'Repeaters' });
    fireEvent.click(repeaters);
    expect(repeaters).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByText('Hilltop Relay')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Tools' }));
    expect(screen.getByRole('button', { name: 'Tools' })).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByRole('button', { name: 'Repeaters' })).toHaveAttribute(
      'aria-expanded',
      'false'
    );
    expect(screen.queryByText('Hilltop Relay')).toBeNull();
    expect(screen.getByText('Packets')).toBeInTheDocument();
  });

  it('shows the last message, a draft, and the time on each row', () => {
    setSmallScreen(true);
    resetPreviewsForTest({
      [getStateKey('channel', TRAIL)]: preview({
        id: 7,
        text: 'Rowan Vale: water at the spring',
        sender_name: 'Rowan Vale',
        received_at: NOW - 60,
      }),
    });
    saveDraft(draftKey('contact', ROWAN), 'see you there', null);
    renderList();
    openSection('Channels');
    const trail = screen.getByText('#trail').closest('[data-testid="chat-row"]') as HTMLElement;
    expect(within(trail).getByTestId('chat-row-preview').textContent).toBe(
      'Rowan Vale: water at the spring'
    );
    openSection('Contacts');
    const rowan = screen.getByText('Rowan Vale').closest('[data-testid="chat-row"]') as HTMLElement;
    expect(within(rowan).getByTestId('chat-row-preview').textContent).toBe('Draft: see you there');
    const ivy = screen.getByText('Ivy Moss').closest('[data-testid="chat-row"]') as HTMLElement;
    expect(within(ivy).getByText('2')).toHaveAttribute('aria-label', '2 unread messages');
  });
});

// jsdom has no PointerEvent: without it the pointer position is lost.
if (typeof window.PointerEvent === 'undefined') {
  class TestPointerEvent extends MouseEvent {
    pointerType: string;
    constructor(type: string, init: PointerEventInit = {}) {
      super(type, init);
      this.pointerType = init.pointerType ?? '';
    }
  }
  Object.defineProperty(window, 'PointerEvent', {
    configurable: true,
    writable: true,
    value: TestPointerEvent,
  });
}

describe('chat row actions', () => {
  beforeEach(() => {
    localStorage.clear();
    resetPreviewsForTest();
  });
  afterEach(() => vi.useRealTimers());

  it('a right-click opens the actions; Mark as read and Mute call through', async () => {
    const chatActions = actions();
    renderList({ chatActions });
    openSection('Contacts');
    fireEvent.contextMenu(screen.getByText('Ivy Moss'));
    const sheet = await screen.findByTestId('chat-action-sheet');
    expect(within(sheet).queryByText('Mute')).toBeNull(); // contacts have no mute
    expect(within(sheet).getByText('Delete contact')).toBeInTheDocument();
    fireEvent.click(within(sheet).getByText('Mark as read'));
    expect(chatActions.onMarkRead).toHaveBeenCalledWith('contact', IVY);

    openSection('Channels');
    fireEvent.contextMenu(screen.getByText('#trail'));
    const again = await screen.findByTestId('chat-action-sheet');
    fireEvent.click(within(again).getByText('Mute'));
    expect(chatActions.onToggleMute).toHaveBeenCalledWith(TRAIL);
  });

  it('the Public channel cannot be deleted from the list', async () => {
    renderList({ chatActions: actions() });
    openSection('Channels');
    fireEvent.contextMenu(screen.getByText('Public'));
    const sheet = await screen.findByTestId('chat-action-sheet');
    expect(within(sheet).getByRole('button', { name: 'Favorite chat' })).toHaveAttribute(
      'aria-pressed',
      'false'
    );
    expect(within(sheet).queryByText('Delete channel')).toBeNull();
  });

  it('a long press opens the actions and does not open the chat', async () => {
    vi.useFakeTimers();
    const onSelect = vi.fn();
    renderList({ chatActions: actions(), onSelect });
    openSection('Contacts');
    const row = screen.getByText('Rowan Vale').closest('[data-testid="chat-row"]') as HTMLElement;
    fireEvent.pointerDown(row, { pointerType: 'touch', clientX: 10, clientY: 10 });
    act(() => vi.advanceTimersByTime(LONG_PRESS_MS + 10));
    fireEvent.pointerUp(row);
    fireEvent.click(row);
    expect(onSelect).not.toHaveBeenCalled();
    vi.useRealTimers();
    await waitFor(() => expect(screen.getByTestId('chat-action-sheet')).toBeInTheDocument());
    // a plain tap afterwards opens the chat
    fireEvent.pointerDown(row, { pointerType: 'touch', clientX: 10, clientY: 10 });
    fireEvent.pointerUp(row);
    fireEvent.click(row);
    expect(onSelect).toHaveBeenCalledTimes(1);
  });

  it('a press that moves (a scroll) does not open the actions', () => {
    vi.useFakeTimers();
    renderList({ chatActions: actions() });
    openSection('Contacts');
    const row = screen.getByText('Rowan Vale').closest('[data-testid="chat-row"]') as HTMLElement;
    fireEvent.pointerDown(row, { pointerType: 'touch', clientX: 10, clientY: 10 });
    fireEvent.pointerMove(row, { pointerType: 'touch', clientX: 10, clientY: 60 });
    act(() => vi.advanceTimersByTime(LONG_PRESS_MS + 10));
    expect(screen.queryByTestId('chat-action-sheet')).toBeNull();
  });
});
