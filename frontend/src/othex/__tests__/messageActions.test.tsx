import { fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { MessageList } from '../../components/MessageList';
import type { Contact, Message } from '../../types';
import { resetDeletedForTests } from '../deletedMessages';

vi.mock('../../components/ui/sonner', () => ({
  toast: Object.assign(vi.fn(), { success: vi.fn(), error: vi.fn() }),
}));
vi.mock('../HeardBy', () => ({ HeardBy: () => null }));

const CHAN = 'C3B889530D4F02DB5662EA13C417F530';
const ROWAN = 'a1'.repeat(32);

function msg(over: Partial<Message> = {}): Message {
  return {
    id: 1,
    type: 'CHAN',
    conversation_key: CHAN,
    text: 'Rowan Vale: anyone on the ridge?',
    sender_timestamp: 1700000000,
    received_at: 1700000001,
    paths: [{ path: 'AABB', path_len: 2, received_at: 1700000001 }],
    txt_type: 0,
    signature: null,
    sender_key: null,
    outgoing: false,
    acked: 0,
    sender_name: 'Rowan Vale',
    ...over,
  };
}

const contacts = [
  { public_key: ROWAN, name: 'Rowan Vale', type: 1, flags: 0, last_seen: 9 } as Contact,
];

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

describe('message actions on small screens', () => {
  const original = window.matchMedia;
  beforeEach(() => resetDeletedForTests());
  afterEach(() => {
    Object.defineProperty(window, 'matchMedia', {
      configurable: true,
      writable: true,
      value: original,
    });
  });

  it('keeps Reply in the row and moves the rest into a sheet', () => {
    setSmallScreen(true);
    const onOpenDm = vi.fn();
    const onInfo = vi.fn();
    render(
      <MessageList
        messages={[msg()]}
        contacts={contacts}
        loading={false}
        othexOnReply={vi.fn()}
        othexOnOpenDm={onOpenDm}
        onOpenContactInfo={onInfo}
      />
    );
    // the avatar replies too; the chip is the one in the row
    expect(document.querySelector('[data-othex-reply]')).not.toBeNull();
    expect(screen.queryByRole('button', { name: 'Copy message' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Message Rowan Vale' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'More actions' }));
    const sheet = screen.getByTestId('message-action-sheet');
    expect(within(sheet).getByText('Copy text')).toBeInTheDocument();
    expect(within(sheet).getByText('Delivery details')).toBeInTheDocument();
    expect(within(sheet).getByText('2 hops')).toBeInTheDocument();
    fireEvent.click(within(sheet).getByText('Message Rowan Vale'));
    expect(onOpenDm).toHaveBeenCalledWith(contacts[0]);
  });

  it('shows the buttons inline on larger screens', () => {
    setSmallScreen(false);
    render(
      <MessageList
        messages={[msg()]}
        contacts={contacts}
        loading={false}
        othexOnReply={vi.fn()}
        othexOnOpenDm={vi.fn()}
        onOpenContactInfo={vi.fn()}
      />
    );
    expect(screen.getByRole('button', { name: 'Copy message' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Message Rowan Vale' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'More actions' })).toBeNull();
  });

  it('keeps every action box inside the bubble padding (1.2.0)', () => {
    for (const small of [false, true]) {
      setSmallScreen(small);
      const { unmount } = render(
        <MessageList
          messages={[msg(), msg({ id: 2, outgoing: true, text: 'Me: here' })]}
          contacts={contacts}
          loading={false}
          othexOnReply={vi.fn()}
          othexOnOpenDm={vi.fn()}
          onOpenContactInfo={vi.fn()}
        />
      );
      const boxes = document.querySelectorAll('.othex-msg-actions button');
      expect(boxes.length).toBeGreaterThan(0);
      for (const b of boxes) {
        expect(b.className).toMatch(/\bh-11\b/);
        expect(b.className).toMatch(/(^|\s)-my-2(\s|$)/);
        expect(b.className).not.toMatch(/-my-3|(^|\s)-m[lrx]-/);
      }
      const bubble = document.querySelector('.group\\/msg')!;
      expect(bubble.className).toMatch(/\bpy-2\b/);
      unmount();
    }
  });

  it('puts a day line before the first message of each day and words delivery', () => {
    setSmallScreen(false);
    const day1 = new Date(2026, 11, 18, 9, 0).getTime() / 1000;
    const day2 = new Date(2026, 11, 19, 9, 0).getTime() / 1000;
    render(
      <MessageList
        messages={[
          msg({ id: 1, received_at: day1, sender_timestamp: day1 }),
          msg({ id: 2, received_at: day1 + 60, sender_timestamp: day1 + 60 }),
          msg({
            id: 3,
            received_at: day2,
            sender_timestamp: day2,
            outgoing: true,
            acked: 2,
            text: 'Me: on my way',
            sender_name: null,
            paths: null,
          }),
        ]}
        contacts={contacts}
        loading={false}
      />
    );
    expect(screen.getAllByTestId('day-separator')).toHaveLength(2);
    expect(screen.getByText('2 echoes')).toBeInTheDocument();
  });

  it('shows the best echo signal on our sends and the hop chip (1.2.0)', () => {
    setSmallScreen(false);
    render(
      <MessageList
        messages={[
          msg({
            id: 1,
            paths: [
              { path: 'AABB', path_len: 2, received_at: 1700000001, snr: 4.5 },
              { path: 'CC', path_len: 1, received_at: 1700000002, snr: 7 },
            ],
          }),
          msg({
            id: 2,
            outgoing: true,
            acked: 2,
            text: 'Me: on my way',
            sender_name: null,
            paths: [
              { path: 'AA', path_len: 1, received_at: 1700000010, snr: -2 },
              { path: 'BB', path_len: 1, received_at: 1700000011, snr: 6 },
            ],
          }),
        ]}
        contacts={contacts}
        loading={false}
      />
    );
    expect(screen.getByText('2 echoes · best 6 dB')).toBeInTheDocument();
    expect(screen.getByText('1 hop · 2 routes · best 7 dB')).toBeInTheDocument();
  });
});
