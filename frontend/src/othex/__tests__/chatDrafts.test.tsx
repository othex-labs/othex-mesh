import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { createRef } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { MessageInput, type MessageInputHandle } from '../../components/MessageInput';
import {
  DRAFT_RECORD_PREFIX,
  LEGACY_DRAFTS_KEY,
  MAX_DRAFTS,
  clearDraft,
  draftKey,
  getDraft,
  replyExcerpt,
  resetDraftsForTest,
  saveDraft,
  useDraftPreviews,
} from '../chat/drafts';
import {
  LEGACY_QUOTES_KEY,
  QUOTES_STORAGE_KEY,
  findQuote,
  recordSentQuote,
  resetQuotesForTest,
  sentQuote,
} from '../chat/quotes';
import { sha256Hex } from '../chat/storageId';
import { quotesFor } from '../chat/QuotedLine';
import type { Message } from '../../types';

vi.mock('../../components/ui/sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), message: vi.fn() },
}));

/** Draft id of "type:id". */
function dk(convo: string): string {
  const [type, id] = convo.split(':');
  return draftKey(type, id);
}

/** Everything this browser keeps, keys and values. */
function stored(): string {
  return Object.keys(localStorage)
    .map((k) => `${k}=${localStorage.getItem(k)}`)
    .join('\n');
}

function input() {
  return screen.getByRole('textbox') as HTMLTextAreaElement;
}

function Composer({
  convo,
  onSend,
  blocked,
  inputRef,
}: {
  convo: string;
  onSend: (t: string) => Promise<Message | void>;
  blocked?: string | null;
  inputRef?: React.Ref<MessageInputHandle>;
}) {
  return (
    <MessageInput
      key={convo}
      ref={inputRef}
      onSend={onSend}
      disabled={false}
      conversationType="channel"
      senderName="Me"
      draftKey={dk(convo)}
      sendBlockedReason={blocked ?? null}
      mentionNames={['Rowan Vale']}
    />
  );
}

describe('drafts store', () => {
  beforeEach(() => {
    localStorage.clear();
    resetDraftsForTest();
  });

  it('keeps one draft per conversation and survives a reload of the store', () => {
    saveDraft(draftKey('channel', 'AA'), 'hello a', null);
    saveDraft(draftKey('contact', 'bb'), 'hello b', { name: 'X', messageId: 3, excerpt: 'hi' });
    resetDraftsForTest(); // like a page reload or a sign-in after 401
    expect(getDraft(dk('channel:AA'))?.text).toBe('hello a');
    expect(getDraft(dk('contact:bb'))?.reply).toEqual({ name: 'X', messageId: 3, excerpt: 'hi' });
  });

  it('drops empty drafts, caps the count and ignores broken storage', () => {
    saveDraft('k', 'x', null);
    saveDraft('k', '   ', null);
    expect(getDraft('k')).toBeNull();
    for (let i = 0; i < MAX_DRAFTS + 5; i++) saveDraft(`k${i}`, `t${i}`, null);
    resetDraftsForTest();
    expect(getDraft('k0')).toBeNull();
    expect(getDraft(`k${MAX_DRAFTS + 4}`)?.text).toBe(`t${MAX_DRAFTS + 4}`);
    localStorage.setItem(LEGACY_DRAFTS_KEY, '{not json');
    localStorage.setItem(`${DRAFT_RECORD_PREFIX}k1`, '{not json');
    resetDraftsForTest();
    expect(getDraft('k1')).toBeNull();
    expect(localStorage.getItem(LEGACY_DRAFTS_KEY)).toBeNull();
  });

  it('shortens a quote to about 60 characters on one line', () => {
    expect(replyExcerpt('short\nline')).toBe('short line');
    const long = 'word '.repeat(30);
    const out = replyExcerpt(long);
    expect(out.length).toBeLessThanOrEqual(60);
    expect(out.endsWith('…')).toBe(true);
  });
});

describe('MessageInput drafts', () => {
  beforeEach(() => {
    localStorage.clear();
    resetDraftsForTest();
    resetQuotesForTest();
  });

  it('restores each conversation its own text when switching', () => {
    const onSend = vi.fn().mockResolvedValue(undefined);
    const { rerender } = render(<Composer convo="channel:A" onSend={onSend} />);
    fireEvent.change(input(), { target: { value: 'for A' } });
    rerender(<Composer convo="channel:B" onSend={onSend} />);
    expect(input().value).toBe('');
    fireEvent.change(input(), { target: { value: 'for B' } });
    rerender(<Composer convo="channel:A" onSend={onSend} />);
    expect(input().value).toBe('for A');
    rerender(<Composer convo="channel:B" onSend={onSend} />);
    expect(input().value).toBe('for B');
  });

  it('clears the draft only after a successful send', async () => {
    const onSend = vi.fn().mockRejectedValueOnce(new Error('nope')).mockResolvedValue(undefined);
    render(<Composer convo="channel:A" onSend={onSend} />);
    fireEvent.change(input(), { target: { value: 'try me' } });
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    await waitFor(() => expect(onSend).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(input().disabled).toBe(false));
    expect(getDraft(dk('channel:A'))?.text).toBe('try me');
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    await waitFor(() => expect(getDraft(dk('channel:A'))).toBeNull());
    expect(input().value).toBe('');
  });

  it('a send that finishes after switching away clears the right draft', async () => {
    let finish: () => void = () => {};
    const onSend = vi.fn(() => new Promise<void>((r) => (finish = r)));
    const { rerender } = render(<Composer convo="channel:A" onSend={onSend} />);
    fireEvent.change(input(), { target: { value: 'from A' } });
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    rerender(<Composer convo="channel:B" onSend={onSend} />);
    fireEvent.change(input(), { target: { value: 'typing in B' } });
    await act(async () => finish());
    expect(getDraft(dk('channel:A'))).toBeNull();
    expect(getDraft(dk('channel:B'))?.text).toBe('typing in B');
    expect(input().value).toBe('typing in B');
  });

  it('keeps text editable but holds Send with the reason', () => {
    const onSend = vi.fn().mockResolvedValue(undefined);
    render(<Composer convo="channel:A" onSend={onSend} blocked="Listen only: sending is off." />);
    fireEvent.change(input(), { target: { value: 'later' } });
    expect(input().disabled).toBe(false);
    expect(input().value).toBe('later');
    expect((screen.getByRole('button', { name: 'Send' }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByTestId('composer-blocked').textContent).toContain('Listen only');
  });

  it('keeps the reply context with the draft and records the quote on send', async () => {
    const onSend = vi.fn().mockResolvedValue(undefined);
    const ref = createRef<MessageInputHandle>();
    const { rerender } = render(<Composer convo="channel:A" onSend={onSend} inputRef={ref} />);
    act(() => ref.current?.replyTo?.('Rowan Vale', { messageId: 7, text: 'Anyone on the ridge?' }));
    expect(screen.getByTestId('composer-reply').textContent).toContain('Anyone on the ridge?');
    rerender(<Composer convo="channel:B" onSend={onSend} inputRef={ref} />);
    expect(screen.queryByTestId('composer-reply')).toBeNull();
    rerender(<Composer convo="channel:A" onSend={onSend} inputRef={ref} />);
    expect(input().value).toBe('@[Rowan Vale] ');
    expect(screen.getByTestId('composer-reply')).toBeTruthy();
    fireEvent.change(input(), { target: { value: '@[Rowan Vale] yes, here' } });
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    await waitFor(() => expect(getDraft(dk('channel:A'))).toBeNull());
    expect(sentQuote(dk('channel:A'), null, '@[Rowan Vale] yes, here')?.excerpt).toBe(
      'Anyone on the ridge?'
    );
  });

  it('drops the reply when its @name is edited away', () => {
    const ref = createRef<MessageInputHandle>();
    render(<Composer convo="channel:A" onSend={vi.fn()} inputRef={ref} />);
    act(() => ref.current?.replyTo?.('Rowan Vale', { messageId: 7, text: 'hi' }));
    fireEvent.change(input(), { target: { value: 'something else' } });
    expect(screen.queryByTestId('composer-reply')).toBeNull();
    clearDraft(dk('channel:A'));
  });
});

describe('quoted replies', () => {
  const base = { conversation_key: 'K', type: 'CHAN', acked: 0, outgoing: false } as const;
  const msgs = [
    { ...base, id: 1, text: 'Rowan Vale: Anyone on the ridge?', sender_name: 'Rowan Vale' },
    { ...base, id: 2, text: 'Me: my own line', outgoing: true, sender_name: null },
    { ...base, id: 3, text: 'Ivy Moss: @[Rowan Vale] yes, here', sender_name: 'Ivy Moss' },
    { ...base, id: 4, text: 'Ivy Moss: @[Me] got it', sender_name: 'Ivy Moss' },
    { ...base, id: 5, text: 'Ivy Moss: plain', sender_name: 'Ivy Moss' },
  ] as unknown as Message[];

  beforeEach(() => {
    localStorage.clear();
    resetQuotesForTest();
  });

  it('quotes the nearest earlier message from the named sender', () => {
    expect(findQuote(msgs, 2, 'channel:K')).toEqual({
      name: 'Rowan Vale',
      excerpt: 'Anyone on the ridge?',
      messageId: 1,
    });
  });

  it('maps every reply in a list to its quote, our own replies from what we sent', () => {
    const own = {
      ...base,
      id: 6,
      text: 'Me: @[Ivy Moss] on my way',
      outgoing: true,
      sender_name: null,
    };
    recordSentQuote(dk('channel:K'), 6, '@[Ivy Moss] on my way', {
      name: 'Ivy Moss',
      excerpt: 'got it',
      messageId: 4,
    });
    const map = quotesFor([...msgs, own as unknown as Message], ['Me', null]);
    expect(map.get(3)?.excerpt).toBe('Anyone on the ridge?');
    expect(map.get(4)?.excerpt).toBe('my own line');
    expect(map.get(6)).toEqual({ name: 'Ivy Moss', excerpt: 'got it', messageId: 4 });
    expect(map.has(5)).toBe(false);
  });

  it('a reply to us quotes our own last message, and plain text has none', () => {
    expect(findQuote(msgs, 3, 'channel:K', ['Me'])?.excerpt).toBe('my own line');
    expect(findQuote(msgs, 4, 'channel:K')).toBeNull();
  });
});

describe('drafts and quotes keep no channel key', () => {
  const SECRET = '0123456789abcdef0123456789abcdef'.toUpperCase();

  beforeEach(() => {
    localStorage.clear();
    resetDraftsForTest();
    resetQuotesForTest();
  });

  it('names a conversation by the first 8 hex of SHA-256', () => {
    expect(sha256Hex('abc')).toBe(
      'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad'
    );
    expect(sha256Hex('')).toBe('e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855');
    expect(draftKey('channel', SECRET)).toBe(sha256Hex(`channel:${SECRET}`).slice(0, 8));
  });

  it('stores drafts and quotes without the key', () => {
    saveDraft(draftKey('channel', SECRET), 'private plans', {
      name: 'Ivy Moss',
      messageId: 4,
      excerpt: 'where?',
    });
    recordSentQuote(draftKey('channel', SECRET), 9, '@[Ivy Moss] here', {
      name: 'Ivy Moss',
      excerpt: 'where?',
      messageId: 4,
    });
    expect(stored()).toContain('private plans');
    expect(stored().toUpperCase()).not.toContain(SECRET);
  });

  it('moves old drafts and quotes to hashed ids and drops the old stores', () => {
    localStorage.setItem(
      LEGACY_DRAFTS_KEY,
      JSON.stringify({ [`channel:${SECRET}`]: { text: 'old draft', reply: null, updatedAt: 1 } })
    );
    localStorage.setItem(
      LEGACY_QUOTES_KEY,
      JSON.stringify({
        [`channel:${SECRET}\n@[Ivy Moss] yes`]: {
          name: 'Ivy Moss',
          excerpt: 'old q',
          messageId: 2,
        },
      })
    );
    const id = draftKey('channel', SECRET);
    expect(getDraft(id)?.text).toBe('old draft');
    expect(sentQuote(id, 77, '@[Ivy Moss] yes')?.excerpt).toBe('old q');
    expect(localStorage.getItem(LEGACY_DRAFTS_KEY)).toBeNull();
    expect(localStorage.getItem(LEGACY_QUOTES_KEY)).toBeNull();
    expect(localStorage.getItem(QUOTES_STORAGE_KEY)).not.toBeNull();
    expect(stored().toUpperCase()).not.toContain(SECRET);
  });
});

describe('drafts in two tabs', () => {
  beforeEach(() => localStorage.clear());

  it('never overwrites the other tab and takes in its edits', async () => {
    vi.resetModules();
    const tabA = await import('../chat/drafts');
    vi.resetModules();
    const tabB = await import('../chat/drafts');
    const alice = tabA.draftKey('contact', 'aa'.repeat(32));
    const bob = tabB.draftKey('contact', 'bb'.repeat(32));
    // Both tabs read the (empty) store first.
    expect(tabA.getDraft(alice)).toBeNull();
    expect(tabB.getDraft(bob)).toBeNull();
    tabA.saveDraft(alice, 'for Alice', null);
    tabB.saveDraft(bob, 'for Bob', null);
    tabA.resetDraftsForTest(); // reload tab A
    expect(tabA.getDraft(alice)?.text).toBe('for Alice');
    expect(tabA.getDraft(bob)?.text).toBe('for Bob');
    // Tab B edits Alice's draft; the browser tells tab A.
    tabB.saveDraft(alice, 'for Alice, edited in B', null);
    const key = `${tabA.DRAFT_RECORD_PREFIX}${alice}`;
    window.dispatchEvent(new StorageEvent('storage', { key, newValue: localStorage.getItem(key) }));
    expect(tabA.getDraft(alice)?.text).toBe('for Alice, edited in B');
    tabB.clearDraft(bob);
    const bobKey = `${tabA.DRAFT_RECORD_PREFIX}${bob}`;
    window.dispatchEvent(new StorageEvent('storage', { key: bobKey, newValue: null }));
    expect(tabA.getDraft(bob)).toBeNull();
    tabA.resetDraftsForTest();
    tabB.resetDraftsForTest();
  });
});

describe('draft safety', () => {
  beforeEach(() => {
    localStorage.clear();
    resetDraftsForTest();
    resetQuotesForTest();
  });

  it('a failed send puts its text back after the chat was reopened and typed in', async () => {
    let fail: (e: Error) => void = () => {};
    const onSend = vi.fn(() => new Promise<void>((_, reject) => (fail = reject)));
    const { rerender } = render(<Composer convo="channel:A" onSend={onSend} />);
    fireEvent.change(input(), { target: { value: 'first message' } });
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    rerender(<Composer convo="channel:B" onSend={onSend} />);
    rerender(<Composer convo="channel:A" onSend={onSend} />);
    expect(input().value).toBe('');
    fireEvent.change(input(), { target: { value: 'second message' } });
    await act(async () => fail(new Error('Radio did not respond')));
    expect(input().value).toBe('first message\nsecond message');
    expect(getDraft(dk('channel:A'))?.text).toBe('first message\nsecond message');
  });

  it('a failed send with nobody typing leaves the draft as it was', async () => {
    let fail: (e: Error) => void = () => {};
    const onSend = vi.fn(() => new Promise<void>((_, reject) => (fail = reject)));
    const { rerender } = render(<Composer convo="channel:A" onSend={onSend} />);
    fireEvent.change(input(), { target: { value: 'only one' } });
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    rerender(<Composer convo="channel:B" onSend={onSend} />);
    await act(async () => fail(new Error('nope')));
    rerender(<Composer convo="channel:A" onSend={onSend} />);
    expect(input().value).toBe('only one');
  });

  it('the chat list sees every edit of a draft', async () => {
    function Preview() {
      return <span data-testid="preview">{useDraftPreviews().get(dk('contact:cc')) ?? '-'}</span>;
    }
    render(<Preview />);
    act(() => saveDraft(dk('contact:cc'), 'H', null));
    expect(screen.getByTestId('preview').textContent).toBe('H');
    act(() => saveDraft(dk('contact:cc'), 'Hello Alice', null));
    await waitFor(() => expect(screen.getByTestId('preview').textContent).toBe('Hello Alice'));
  });

  it('two identical replies each keep their own quote, by message id', async () => {
    const conv = dk('channel:K');
    recordSentQuote(conv, 10, '@[Alice] yes', { name: 'Alice', excerpt: 'first q', messageId: 1 });
    recordSentQuote(conv, 20, '@[Alice] yes', { name: 'Alice', excerpt: 'second q', messageId: 2 });
    expect(sentQuote(conv, 10, '@[Alice] yes')?.excerpt).toBe('first q');
    expect(sentQuote(conv, 20, '@[Alice] yes')?.excerpt).toBe('second q');
    // The composer records under the id the server gave the sent message.
    const onSend = vi.fn().mockResolvedValue({ id: 42 } as Message);
    const ref = createRef<MessageInputHandle>();
    render(<Composer convo="channel:K" onSend={onSend} inputRef={ref} />);
    act(() => ref.current?.replyTo?.('Rowan Vale', { messageId: 7, text: 'Ridge?' }));
    fireEvent.change(input(), { target: { value: '@[Rowan Vale] yes' } });
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    await waitFor(() => expect(getDraft(conv)).toBeNull());
    expect(sentQuote(conv, 42, '@[Rowan Vale] yes')?.excerpt).toBe('Ridge?');
    expect(sentQuote(conv, null, '@[Rowan Vale] yes')).toBeNull();
  });
});
