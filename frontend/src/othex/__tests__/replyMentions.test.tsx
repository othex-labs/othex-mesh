import { createRef } from 'react';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { MessageInput, type MessageInputHandle } from '../../components/MessageInput';
import { MessageList } from '../../components/MessageList';
import { CONTACT_TYPE_REPEATER, type Contact, type Message } from '../../types';
import {
  applyMentionPick,
  applyReplyMention,
  collectMentionNames,
  mentionDetails,
  findMentionQuery,
  rankMentionCandidates,
  replaceOutsideMentions,
} from '../mentions';
import { replyInComposer } from '../ReplyChip';

vi.mock('../../components/ui/sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn() },
}));
vi.mock('../RadioPicker', () => ({ RadioPicker: () => null }));
vi.mock('../HeardBy', () => ({ HeardBy: () => null }));

const bytes = (s: string) => new TextEncoder().encode(s).length;

function msg(overrides: Partial<Message> = {}): Message {
  return {
    id: 1,
    type: 'CHAN',
    conversation_key: 'C3B889530D4F02DB5662EA13C417F530',
    text: 'Alice: hello world',
    sender_timestamp: 1700000000,
    received_at: 1700000001,
    paths: null,
    txt_type: 0,
    signature: null,
    sender_key: null,
    outgoing: false,
    acked: 0,
    sender_name: null,
    ...overrides,
  };
}

function contact(name: string, overrides: Partial<Contact> = {}): Contact {
  return {
    public_key: name.padEnd(64, '0').slice(0, 64),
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
    ...overrides,
  };
}

describe('reply mention text', () => {
  it('puts the mention first and keeps what was typed', () => {
    expect(applyReplyMention('', 'Bob')).toEqual({ text: '@[Bob] ', caret: 7 });
    expect(applyReplyMention('see you', 'Bob').text).toBe('@[Bob] see you');
  });

  it('replaces a reply begun to someone else, keeping the text after it', () => {
    expect(applyReplyMention('@[Al Green] on my way', 'Bob').text).toBe('@[Bob] on my way');
    // names holding brackets are recognised when known
    expect(applyReplyMention('@[[Bot]] hi', 'Bob', ['[Bot]']).text).toBe('@[Bob] hi');
    expect(applyReplyMention('@[Na]me] x', 'Bob', ['Na]me']).text).toBe('@[Bob] x');
    expect(applyReplyMention('@[[Bot] Echo] hello', 'Joe', ['[Bot] Echo']).text).toBe(
      '@[Joe] hello'
    );
  });

  it('never cuts draft text when the leading mention is unsure', () => {
    expect(applyReplyMention('@[Bob], check [A] here', 'Joe').text).toBe(
      '@[Joe] @[Bob], check [A] here'
    );
    expect(applyReplyMention('@[[Bot] Echo] hello', 'Joe').text).toBe('@[Joe] @[[Bot] Echo] hello');
    expect(applyReplyMention('@[Bob]] x', 'Joe').text).toBe('@[Joe] @[Bob]] x');
  });

  it('never adds the same mention twice', () => {
    const r = applyReplyMention('hey @[Bob] ok', 'Bob');
    expect(r.text).toBe('hey @[Bob] ok');
    expect(r.caret).toBe(r.text.length);
    expect(applyReplyMention('@[Bob] ', 'Bob').text).toBe('@[Bob] ');
  });

  it('keeps names with spaces, emoji and brackets as they are', () => {
    expect(applyReplyMention('', '⚡️Rowan Base').text).toBe('@[⚡️Rowan Base] ');
    expect(applyReplyMention('', '[Bot] Echo').text).toBe('@[[Bot] Echo] ');
  });

  it('ignores a name with a line break', () => {
    expect(applyReplyMention('hi', 'a\nb').text).toBe('hi');
  });
});

describe('@ query at the caret', () => {
  it('finds "@" at the start or after a space', () => {
    expect(findMentionQuery('@', 1)).toEqual({ start: 0, end: 1, query: '' });
    expect(findMentionQuery('hi @jo', 6)).toEqual({ start: 3, end: 6, query: 'jo' });
    expect(findMentionQuery('hi @[Jo', 7)?.query).toBe('Jo');
    expect(findMentionQuery('@John S', 7)?.query).toBe('John S');
  });

  it('ignores e-mail style "@", finished mentions and other lines', () => {
    expect(findMentionQuery('mail a@b', 8)).toBeNull();
    expect(findMentionQuery('@[Bob] hi', 9)).toBeNull();
    expect(findMentionQuery('@jo\nx', 5)).toBeNull();
    expect(findMentionQuery('@ jo', 4)).toBeNull();
    expect(findMentionQuery('no at here', 10)).toBeNull();
  });

  it('follows the caret, not the end of the text', () => {
    expect(findMentionQuery('@jo and more', 3)).toEqual({ start: 0, end: 3, query: 'jo' });
  });

  it('takes in the rest of the word after the caret', () => {
    expect(findMentionQuery('@jo', 2)).toEqual({ start: 0, end: 3, query: 'j' });
    expect(applyMentionPick('@jo', { start: 0, end: 3 }, 'Joe').text).toBe('@[Joe] ');
  });

  it('is not a query inside a finished mention or over a selection', () => {
    expect(findMentionQuery('@[Joe] ', 4)).toBeNull();
    expect(findMentionQuery('@[Joe]', 6)).toBeNull();
    expect(findMentionQuery('@[[Bot] Echo] hi', 5)).toBeNull();
    expect(findMentionQuery('@jo', 1, 3)).toBeNull();
  });
});

describe('ranking names', () => {
  const names = ['Mojo', 'Joe Smith', '⚡️Rowan', 'Bob Jones', 'jolene', 'Al'];

  it('starts-with first, then word starts, then anywhere; source order kept', () => {
    expect(rankMentionCandidates(names, 'jo')).toEqual([
      'Joe Smith',
      'jolene',
      'Bob Jones',
      'Mojo',
    ]);
  });

  it('finds names past leading emoji', () => {
    expect(rankMentionCandidates(names, 'ro')).toEqual(['⚡️Rowan']);
  });

  it('keeps at most `limit` in every rank', () => {
    const many = Array.from({ length: 50 }, (_, i) => `x${i}ab`);
    expect(rankMentionCandidates([...many, 'ab first'], 'ab')).toEqual([
      'ab first',
      ...many.slice(0, 7),
    ]);
  });

  it('shows everything for a bare "@", capped at 8', () => {
    const many = Array.from({ length: 20 }, (_, i) => `N${i}`);
    expect(rankMentionCandidates(many, '')).toHaveLength(8);
  });

  it('replaces the partial "@foo" with the full name', () => {
    expect(applyMentionPick('hi @jo', { start: 3, end: 6 }, 'Joe Smith')).toEqual({
      text: 'hi @[Joe Smith] ',
      caret: 16,
    });
    // a space already after the caret is reused
    expect(applyMentionPick('@jo there', { start: 0, end: 3 }, 'Joe')).toEqual({
      text: '@[Joe] there',
      caret: 7,
    });
  });
});

describe('screen-name sources', () => {
  it('recent channel senders first, then contacts; deduped; no self or repeaters', () => {
    const messages = [
      msg({ id: 1, text: 'Old Timer: hi', received_at: 10 }),
      msg({ id: 2, sender_name: 'Newest', text: 'Newest: yo', received_at: 30 }),
      msg({ id: 3, text: 'Middle: hey', received_at: 20 }),
      msg({ id: 4, text: 'Me: mine', received_at: 40, outgoing: true }),
      msg({ id: 5, text: 'Middle: again', received_at: 15 }),
    ];
    const contacts = [
      contact('Quiet', { last_seen: 5 }),
      contact('Middle', { last_seen: 50 }),
      contact('Rpt', { type: CONTACT_TYPE_REPEATER, last_seen: 99 }),
      contact('Loud', { last_advert: 60 }),
      contact('Me', { last_seen: 70 }),
    ];
    expect(collectMentionNames(messages, contacts, 'Me')).toEqual([
      'Newest',
      'Middle',
      'Old Timer',
      'Loud',
      'Quiet',
    ]);
    // rows show the newest time heard: a message here or the contact, whichever is newer
    const details = mentionDetails(messages, contacts);
    expect(details.get('Newest')?.lastHeard).toBe(30);
    expect(details.get('Middle')?.lastHeard).toBe(50);
    expect(details.get('Old Timer')).toEqual({ publicKey: null, lastHeard: 10 });
  });
});

describe('text replacement around mentions', () => {
  const upper = (seg: string, cursor: number) =>
    seg === seg.toUpperCase() ? null : { text: seg.toUpperCase(), cursor };

  it('leaves finished mentions alone and keeps the caret', () => {
    expect(replaceOutsideMentions('@[Алекс] hi', 11, upper)).toEqual({
      text: '@[Алекс] HI',
      cursor: 11,
    });
    expect(replaceOutsideMentions('@[Алекс] ', 9, upper)).toBeNull();
  });
});

describe('reply from the message list', () => {
  it('name, avatar and Reply chip all reply; a chip on every incoming message', () => {
    const onReply = vi.fn();
    render(
      <MessageList
        messages={[
          msg({ id: 1, text: 'Alice: first', received_at: 1 }),
          msg({ id: 2, text: 'Alice: second', received_at: 2 }),
          msg({ id: 3, text: 'Me: mine', received_at: 3, outgoing: true }),
        ]}
        contacts={[]}
        loading={false}
        othexOnReply={onReply}
        onOpenContactInfo={() => {}}
      />
    );
    // one chip per incoming message (none for our own)
    const chips = document.querySelectorAll<HTMLElement>('[data-othex-reply]');
    expect(chips).toHaveLength(2);
    chips.forEach((b) => fireEvent.click(b));
    expect(onReply).toHaveBeenCalledTimes(2);
    // the avatar (one per run of messages from the same sender)
    const avatars = screen
      .getAllByRole('button', { name: 'Reply to Alice' })
      .filter((b) => !b.hasAttribute('data-othex-reply'));
    expect(avatars).toHaveLength(1);
    fireEvent.click(avatars[0]);
    expect(onReply).toHaveBeenCalledTimes(3);
    // the sender name
    const names = document.querySelectorAll<HTMLElement>('span[title="Reply to Alice"]');
    expect(names).toHaveLength(1);
    fireEvent.click(names[0]);
    expect(onReply).toHaveBeenCalledTimes(4);
    expect(onReply.mock.calls.every(([n]) => n === 'Alice')).toBe(true);
    expect(screen.queryByRole('button', { name: 'View info for Alice' })).toBeNull();
  });

  it('offers no Reply for a channel message without a real sender name', () => {
    render(
      <MessageList
        messages={[msg({ text: 'no sender prefix here' })]}
        contacts={[]}
        loading={false}
        othexOnReply={vi.fn()}
      />
    );
    expect(document.querySelector('[data-othex-reply]')).toBeNull();
  });

  it('replies to a sender really named "Unknown"', () => {
    const onReply = vi.fn();
    render(
      <MessageList
        messages={[msg({ text: 'Unknown: hi' })]}
        contacts={[]}
        loading={false}
        othexOnReply={onReply}
      />
    );
    fireEvent.click(document.querySelector<HTMLElement>('[data-othex-reply]')!);
    expect(onReply).toHaveBeenCalledWith('Unknown', expect.objectContaining({ messageId: 1 }));
  });

  it('keeps the avatar opening the contact in a DM', () => {
    const onInfo = vi.fn();
    const onReply = vi.fn();
    const key = 'ab'.repeat(32);
    render(
      <MessageList
        messages={[msg({ type: 'PRIV', conversation_key: key, text: 'hello' })]}
        contacts={[contact('Dee', { public_key: key })]}
        loading={false}
        othexOnReply={onReply}
        onOpenContactInfo={onInfo}
      />
    );
    fireEvent.click(screen.getByRole('button', { name: 'View info for Dee' }));
    expect(onInfo).toHaveBeenCalled();
    const chip = screen
      .getAllByRole('button', { name: 'Reply to Dee' })
      .find((b) => b.hasAttribute('data-othex-reply'))!;
    fireEvent.click(chip);
    expect(onReply).toHaveBeenCalledWith('Dee', { messageId: 1, text: 'hello' });
  });

  it('shows no Reply without the hook (core behavior)', () => {
    render(<MessageList messages={[msg()]} contacts={[]} loading={false} />);
    expect(document.querySelector('[data-othex-reply]')).toBeNull();
  });
});

describe('replyInComposer', () => {
  it('mentions in channels and only focuses in DMs', () => {
    const handle = { appendText: vi.fn(), focus: vi.fn(), replyTo: vi.fn() };
    const ref = { current: handle };
    replyInComposer(ref, 'Bob');
    expect(handle.replyTo).toHaveBeenCalledWith('Bob', undefined);
    replyInComposer(ref, null);
    expect(handle.replyTo).toHaveBeenLastCalledWith(null, undefined);
  });

  it('falls back to core appendText / focus', () => {
    const handle = { appendText: vi.fn(), focus: vi.fn() };
    replyInComposer({ current: handle }, 'Bob');
    expect(handle.appendText).toHaveBeenCalledWith('@[Bob] ');
    replyInComposer({ current: handle }, null);
    expect(handle.focus).toHaveBeenCalled();
  });
});

describe('composer', () => {
  const onSend = vi.fn().mockResolvedValue(undefined);
  beforeEach(() => onSend.mockClear());

  function setup(names?: string[], send = onSend) {
    const ref = createRef<MessageInputHandle>();
    const ui = (n?: string[]) => (
      <MessageInput
        ref={ref}
        onSend={send}
        disabled={false}
        conversationType="channel"
        senderName="Me"
        placeholder="Type a message..."
        mentionNames={n}
      />
    );
    const { rerender } = render(ui(names));
    const input = screen.getByPlaceholderText('Type a message...') as HTMLTextAreaElement;
    return { ref, input, rerender: (n?: string[]) => rerender(ui(n)) };
  }

  function type(input: HTMLTextAreaElement, value: string, caret = value.length) {
    fireEvent.change(input, { target: { value, selectionStart: caret, selectionEnd: caret } });
  }

  it('replyTo inserts the mention once, keeps typed text, caret at the end, focused', () => {
    const { ref, input } = setup();
    type(input, 'on my way');
    act(() => ref.current!.replyTo!('Bob'));
    expect(input.value).toBe('@[Bob] on my way');
    expect(document.activeElement).toBe(input);
    expect(input.selectionStart).toBe(input.value.length);
    act(() => ref.current!.replyTo!('Bob'));
    expect(input.value).toBe('@[Bob] on my way');
    act(() => ref.current!.replyTo!(null));
    expect(input.value).toBe('@[Bob] on my way');
  });

  it('counts the mention in UTF-8 bytes against the channel limit', () => {
    const { ref } = setup();
    act(() => ref.current!.replyTo!('⚡️Rowan'));
    // channel limit = 160 - "Me" - ": " = 156; the space after it is not sent
    expect(screen.getAllByText(new RegExp(`^${bytes('@[⚡️Rowan]')}/156`)).length).toBeGreaterThan(
      0
    );
    expect(bytes('@[⚡️Rowan]')).toBe(14);
  });

  it('opens the list on "@", filters as you type and picks with Enter', () => {
    const { input } = setup(['Joe Smith', 'Jolene', 'Bob']);
    type(input, '@');
    expect(screen.getAllByRole('option')).toHaveLength(3);
    type(input, '@jo');
    expect(screen.getAllByRole('option').map((o) => o.getAttribute('aria-label'))).toEqual([
      'Joe Smith',
      'Jolene',
    ]);
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(input.value).toBe('@[Joe Smith] ');
    expect(input.selectionStart).toBe(input.value.length);
    expect(screen.queryByRole('listbox')).toBeNull();
    expect(onSend).not.toHaveBeenCalled();
    expect(screen.getAllByText(new RegExp(`^${bytes('@[Joe Smith]')}/156`)).length).toBeGreaterThan(
      0
    );
  });

  it('moves with arrows, picks with Tab, mid-text', () => {
    const { input } = setup(['Joe Smith', 'Jolene', 'Bob']);
    type(input, 'hi @jo');
    fireEvent.keyDown(input, { key: 'ArrowDown' });
    expect(screen.getAllByRole('option')[1]).toHaveAttribute('aria-selected', 'true');
    fireEvent.keyDown(input, { key: 'ArrowDown' });
    // two names: down wraps to the first, up wraps back to the last
    expect(screen.getAllByRole('option')[0]).toHaveAttribute('aria-selected', 'true');
    fireEvent.keyDown(input, { key: 'ArrowUp' });
    expect(screen.getAllByRole('option')[1]).toHaveAttribute('aria-selected', 'true');
    fireEvent.keyDown(input, { key: 'Tab' });
    expect(input.value).toBe('hi @[Jolene] ');
  });

  it('picks by tap and keeps focus', () => {
    const { input } = setup(['Joe Smith', 'Bob']);
    input.focus();
    type(input, 'x @b');
    const opt = screen.getByRole('option', { name: /Bob/ });
    const down = fireEvent.mouseDown(opt);
    expect(down).toBe(false); // default prevented: the composer keeps focus
    fireEvent.click(opt);
    expect(input.value).toBe('x @[Bob] ');
    expect(document.activeElement).toBe(input);
  });

  it('Escape closes the list and Enter then sends', async () => {
    const { input } = setup(['Joe']);
    type(input, '@jo');
    fireEvent.keyDown(input, { key: 'Escape' });
    expect(screen.queryByRole('listbox')).toBeNull();
    await act(async () => {
      fireEvent.keyDown(input, { key: 'Enter' });
    });
    expect(onSend).toHaveBeenCalledWith('@jo');
  });

  it('Enter sends when the list is closed', async () => {
    const { input } = setup(['Joe']);
    type(input, 'hello @zed');
    expect(screen.queryByRole('listbox')).toBeNull();
    await act(async () => {
      fireEvent.keyDown(input, { key: 'Enter' });
    });
    expect(onSend).toHaveBeenCalledWith('hello @zed');
  });

  it('a phone keyboard Enter (line break as input, keyCode 229) picks instead of sending', async () => {
    const { input } = setup(['Joe']);
    type(input, '@jo');
    await act(async () => {
      fireEvent.keyDown(input, { key: 'Enter', keyCode: 229 });
    });
    expect(onSend).not.toHaveBeenCalled();
    type(input, '@jo\n');
    expect(input.value).toBe('@[Joe] ');
    expect(onSend).not.toHaveBeenCalled();
  });

  it('Shift+Enter with the list open is a newline, never a pick or send', () => {
    const { input } = setup(['Joe']);
    type(input, '@jo');
    fireEvent.keyDown(input, { key: 'Enter', shiftKey: true });
    type(input, '@jo\n');
    expect(input.value).toBe('@jo\n');
    expect(onSend).not.toHaveBeenCalled();
  });

  it('keeps the highlighted name when new names arrive; never inserts a missing one', () => {
    const { input, rerender } = setup(['Joe', 'Jolene']);
    type(input, '@jo');
    fireEvent.keyDown(input, { key: 'ArrowDown' });
    rerender(['Jon', 'Joe', 'Jolene']); // a new sender arrives first
    expect(screen.getByRole('option', { name: /Jolene/ })).toHaveAttribute('aria-selected', 'true');
    rerender(['Joe']); // the highlighted name left the list
    expect(screen.getAllByRole('option')[0]).toHaveAttribute('aria-selected', 'true');
    expect(input.getAttribute('aria-activedescendant')).toBe(screen.getAllByRole('option')[0].id);
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(input.value).toBe('@[Joe] ');
  });

  it('a pick replaces the whole "@word" even with the caret inside it', () => {
    const { input } = setup(['Joe']);
    type(input, '@jo', 2);
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(input.value).toBe('@[Joe] ');
  });

  it('no list inside a finished mention or over a selection', () => {
    const { input } = setup(['Joe']);
    type(input, '@[Joe] ', 4);
    expect(screen.queryByRole('listbox')).toBeNull();
    fireEvent.change(input, { target: { value: '@jo', selectionStart: 1, selectionEnd: 3 } });
    expect(screen.queryByRole('listbox')).toBeNull();
  });

  it('Shift+Tab moves focus as usual', () => {
    const { input } = setup(['Joe']);
    type(input, '@jo');
    fireEvent.keyDown(input, { key: 'Tab', shiftKey: true });
    expect(input.value).toBe('@jo');
  });

  it('Enter that confirms an input-method word never sends, list open or not', async () => {
    const { input } = setup(['Joe']);
    type(input, '@上');
    expect(screen.queryByRole('listbox')).toBeNull();
    await act(async () => {
      fireEvent.keyDown(input, { key: 'Enter', isComposing: true, keyCode: 229 });
    });
    expect(onSend).not.toHaveBeenCalled();
  });

  it('a pasted line break is text, not a pick', () => {
    const { input } = setup(['Joe']);
    type(input, '@jo');
    const ev = new InputEvent('input', { bubbles: true, inputType: 'insertFromPaste' });
    Object.defineProperty(input, 'selectionStart', { value: 4, configurable: true });
    Object.defineProperty(input, 'selectionEnd', { value: 4, configurable: true });
    const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')!.set!;
    setter.call(input, '@jo\n');
    fireEvent(input, ev);
    expect(input.value).toBe('@jo\n');
  });

  it('a reply and an append in the same batch both land', () => {
    const { ref, input } = setup();
    type(input, 'Hi');
    act(() => {
      ref.current!.appendText(' there');
      ref.current!.replyTo!('Bob');
    });
    expect(input.value).toBe('@[Bob] Hi there');
  });

  it('a reply while a send is out does not touch the draft', async () => {
    let finish!: () => void;
    const slow = vi.fn(() => new Promise<void>((r) => (finish = r)));
    const { ref, input } = setup(undefined, slow);
    type(input, 'first');
    await act(async () => {
      fireEvent.keyDown(input, { key: 'Enter' });
    });
    act(() => ref.current!.replyTo!('Bob'));
    expect(input.value).toBe('first'); // untouched while it goes out
    await act(async () => finish());
    expect(slow).toHaveBeenCalledWith('first');
    expect(input.value).toBe('');
  });

  it('text replacement leaves the replied-to name exact', () => {
    localStorage.setItem('remoteterm-text-replace-enabled', 'true');
    try {
      const { ref, input } = setup();
      act(() => ref.current!.replyTo!('Алекс'));
      fireEvent.change(input, {
        target: { value: '@[Алекс] сx', selectionStart: 11, selectionEnd: 11 },
      });
      expect(input.value).toBe('@[Алекс] cx');
    } finally {
      localStorage.removeItem('remoteterm-text-replace-enabled');
    }
  });

  it('no list without names (DMs)', () => {
    const { input } = setup(undefined);
    type(input, '@jo');
    expect(screen.queryByRole('listbox')).toBeNull();
  });
});
