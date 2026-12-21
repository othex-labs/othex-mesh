import { fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { MessageList } from '../../components/MessageList';
import { toast } from '../../components/ui/sonner';
import type { Contact, Message } from '../../types';
import { resetDeletedForTests } from '../deletedMessages';
import { setRadiosState, type OthexRadiosState } from '../radioChoice';
import { DM_UNKNOWN_HINT, resolveSenderContact, senderActions } from '../SenderButtons';

vi.mock('../../components/ui/sonner', () => ({
  toast: Object.assign(vi.fn(), { success: vi.fn(), error: vi.fn() }),
}));
vi.mock('../RadioPicker', () => ({ RadioPicker: () => null }));
vi.mock('../HeardBy', () => ({ HeardBy: () => null }));

const CHAN = 'C3B889530D4F02DB5662EA13C417F530';
const ALICE = 'a1'.repeat(32);
const ALICE_OLD = 'a2'.repeat(32);
const BOB_REPEATER = 'b0'.repeat(32);
const OWN_OTHER_RADIO = 'f1'.repeat(32);

function contact(over: Partial<Contact>): Contact {
  return {
    public_key: 'cc'.repeat(32),
    name: 'Somebody',
    type: 1,
    flags: 0,
    last_advert: 100,
    last_seen: 100,
    ...over,
  } as Contact;
}

function msg(over: Partial<Message> = {}): Message {
  return {
    id: 1,
    type: 'CHAN',
    conversation_key: CHAN,
    text: 'Alice: hello',
    sender_timestamp: 1700000000,
    received_at: 1700000001,
    paths: null,
    txt_type: 0,
    signature: null,
    sender_key: null,
    outgoing: false,
    acked: 0,
    sender_name: 'Alice',
    ...over,
  };
}

const contacts = [
  contact({ public_key: ALICE_OLD, name: 'Alice', last_seen: 50, last_advert: 40 }),
  contact({ public_key: ALICE, name: 'Alice', last_seen: 90, last_advert: 300 }),
  contact({ public_key: BOB_REPEATER, name: 'Bob', type: 2, last_seen: 999 }),
  contact({ public_key: 'dd'.repeat(6), name: 'Dora', last_seen: 999 }), // prefix only
];

describe('resolving a sender to a contact', () => {
  it('matches the exact name and prefers the most recently heard', () => {
    expect(resolveSenderContact(contacts, null, 'Alice')?.public_key).toBe(ALICE);
    expect(resolveSenderContact(contacts, null, 'alice')).toBeNull();
    expect(resolveSenderContact(contacts, null, 'Nobody')).toBeNull();
  });

  it('never picks a repeater or a key-prefix-only contact', () => {
    expect(resolveSenderContact(contacts, null, 'Bob')).toBeNull();
    expect(resolveSenderContact(contacts, null, 'Dora')).toBeNull();
  });

  it('lets a full sender key decide on its own', () => {
    expect(resolveSenderContact(contacts, ALICE_OLD, 'Alice')?.public_key).toBe(ALICE_OLD);
    // same name, another key: someone else, not in our contacts
    expect(resolveSenderContact(contacts, 'ef'.repeat(32), 'Alice')).toBeNull();
  });

  it('a key prefix shared with a repeater stays ambiguous', () => {
    const clash = [
      ...contacts,
      contact({ public_key: 'a1a1a1' + '00'.repeat(29), name: 'Mast', type: 2 }),
    ];
    expect(resolveSenderContact(clash, 'a1a1a1', null)).toBeNull();
    // a prefix that points at a repeater alone never opens a chat
    expect(resolveSenderContact(contacts, 'b0b0b0', null)).toBeNull();
    // the name still settles it when it matches one of them
    expect(resolveSenderContact(clash, 'a1a1a1', 'Alice')?.public_key).toBe(ALICE);
  });

  it('narrows by a key prefix', () => {
    expect(resolveSenderContact(contacts, 'a2a2a2', null)?.public_key).toBe(ALICE_OLD);
    expect(resolveSenderContact(contacts, 'a2a2a2', 'Alice')?.public_key).toBe(ALICE_OLD);
    expect(resolveSenderContact(contacts, '9999', 'Alice')).toBeNull();
  });
});

describe('which sender buttons a message gets', () => {
  const opts = (over = {}) => ({
    contacts,
    isRoomServer: false,
    senderName: 'Alice',
    displayName: 'Alice',
    ...over,
  });

  it('channel messages: Message and About for the resolved contact', () => {
    const a = senderActions(msg(), opts());
    // two contacts are called Alice: Message offers both, most recently heard first
    expect(a.dm).toEqual({
      name: 'Alice',
      contact: expect.objectContaining({ public_key: ALICE }),
      choices: [
        expect.objectContaining({ public_key: ALICE }),
        expect.objectContaining({ public_key: ALICE_OLD }),
      ],
    });
    const single = senderActions(msg(), opts({ contacts: [contacts[1]] }));
    expect(single.dm).toEqual({
      name: 'Alice',
      contact: expect.objectContaining({ public_key: ALICE }),
    });
    expect(a.info).toEqual({ name: 'Alice', key: ALICE, fromChannel: true });
  });

  it('unknown channel sender: Message without a contact, About opens the name-only view', () => {
    const a = senderActions(
      msg({ text: 'Zed: hi', sender_name: 'Zed' }),
      opts({ senderName: 'Zed' })
    );
    expect(a.dm).toEqual({ name: 'Zed', contact: null });
    expect(a.info).toEqual({ name: 'Zed', key: 'name:Zed', fromChannel: true });
  });

  it('room-server messages get both; DMs get About only; own messages get neither', () => {
    const room = senderActions(
      msg({ type: 'PRIV', conversation_key: 'ee'.repeat(32), sender_key: 'a1a1a1' }),
      opts({ isRoomServer: true })
    );
    expect(room.dm?.contact?.public_key).toBe(ALICE);
    expect(room.info?.fromChannel).toBe(true);

    const dm = senderActions(
      msg({ type: 'PRIV', conversation_key: ALICE, sender_name: null }),
      opts({ senderName: null })
    );
    expect(dm.dm).toBeNull();
    expect(dm.info).toEqual({ name: 'Alice', key: ALICE, fromChannel: false });

    expect(senderActions(msg({ outgoing: true }), opts())).toEqual({ dm: null, info: null });
    // our send as another of our radios stored it: still ours
    expect(senderActions(msg({ sender_key: OWN_OTHER_RADIO }), opts({ own: true }))).toEqual({
      dm: null,
      info: null,
    });
  });

  it('a message without a name or key gets neither', () => {
    expect(
      senderActions(msg({ sender_name: null, text: '\u0001\u0002' }), opts({ senderName: null }))
    ).toEqual({ dm: null, info: null });
  });
});

describe('Message and About buttons in the chat', () => {
  beforeEach(() => {
    resetDeletedForTests();
    setRadiosState({
      profile: { name: 'Me' } as OthexRadiosState['profile'],
      radios: [],
      read_only: false,
      note: '',
    });
    vi.mocked(toast).mockClear();
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({ ok: true, status: 200, json: async () => ({ radios: [] }) })
    );
  });
  afterEach(() => vi.unstubAllGlobals());

  function renderList(messages: Message[]) {
    const onOpenDm = vi.fn();
    const onOpenInfo = vi.fn();
    render(
      <MessageList
        messages={messages}
        contacts={contacts}
        loading={false}
        othexOnReply={vi.fn()}
        othexOnOpenDm={onOpenDm}
        onOpenContactInfo={onOpenInfo}
      />
    );
    return { onOpenDm, onOpenInfo };
  }

  it('opens the direct chat and the info pane of a known channel sender', () => {
    const { onOpenDm, onOpenInfo } = renderList([msg()]);
    fireEvent.click(screen.getByRole('button', { name: 'Message Alice' }));
    // the name is shared: a chooser asks which Alice, with key, last heard and route
    expect(onOpenDm).not.toHaveBeenCalled();
    const chooser = screen.getByTestId('sender-chooser');
    const rows = within(chooser).getAllByRole('button');
    expect(rows).toHaveLength(2);
    expect(rows[0].textContent).toContain(`Key ${ALICE.slice(0, 8).toUpperCase()}`);
    expect(rows[0].textContent).toContain('heard most recently');
    expect(rows[1].textContent).toContain(`Key ${ALICE_OLD.slice(0, 8).toUpperCase()}`);
    fireEvent.click(rows[1]);
    expect(onOpenDm).toHaveBeenCalledWith(expect.objectContaining({ public_key: ALICE_OLD }));
    expect(screen.queryByTestId('sender-chooser')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'About Alice' }));
    expect(onOpenInfo).toHaveBeenCalledWith(ALICE, true);
    // the labeled Reply pill stays next to them, all in one action row
    const row = document.querySelector('[data-othex-reply]')!.parentElement!;
    expect(row.className).toMatch(/whitespace-nowrap/);
    expect(row.contains(screen.getByRole('button', { name: 'Message Alice' }))).toBe(true);
    for (const name of ['Message Alice', 'About Alice']) {
      const cls = screen.getByRole('button', { name }).className;
      expect(cls).toMatch(/\bh-11\b.*\bw-11\b/);
      // full 44px boxes side by side: no negative side margins that overlap a neighbor
      expect(cls).not.toMatch(/(^|\s)-m[lrx]-/);
    }
    expect(screen.getByRole('button', { name: 'Copy message' }).className).not.toMatch(
      /(^|\s)-m[lrx]-/
    );
  });

  it('an unknown sender: Message is disabled with the hint, About still opens', () => {
    const { onOpenDm, onOpenInfo } = renderList([msg({ text: 'Zed: hi', sender_name: 'Zed' })]);
    const dm = screen.getByRole('button', { name: 'Message Zed' });
    expect(dm).toHaveAttribute('aria-disabled', 'true');
    expect(dm).toHaveAttribute('title', DM_UNKNOWN_HINT);
    expect(DM_UNKNOWN_HINT).toBe("Not in your contacts yet. Their advert hasn't been heard.");
    fireEvent.click(dm);
    expect(onOpenDm).not.toHaveBeenCalled();
    expect(toast).toHaveBeenCalledWith(DM_UNKNOWN_HINT, expect.anything());
    fireEvent.click(screen.getByRole('button', { name: 'About Zed' }));
    expect(onOpenInfo).toHaveBeenCalledWith('name:Zed', true);
  });

  it('a copy of our send stored by another of our radios keeps Delete, gets no Message or About', () => {
    const radio = (id: number, pubkey: string) => ({
      id,
      label: 'Me',
      transport: 'tcp' as const,
      address: '127.0.0.1',
      port: 5000 + id,
      pubkey,
      name: 'Me',
      last_seen: null,
      enabled: true,
      is_primary: id === 1,
      online: true,
      connecting: false,
      last_error: null,
      name_matches_profile: true,
    });
    const state: OthexRadiosState = {
      profile: { name: 'Me' } as OthexRadiosState['profile'],
      radios: [radio(1, 'ee'.repeat(32)), radio(2, OWN_OTHER_RADIO)],
      read_only: false,
      note: '',
    };
    setRadiosState(state);
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({ ok: true, status: 200, json: async () => state })
    );
    renderList([msg({ text: 'Me: on my way', sender_name: 'Me', sender_key: OWN_OTHER_RADIO })]);
    expect(screen.getByRole('button', { name: 'Delete from your archive' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^(Message|About) / })).toBeNull();
  });

  it('in a DM: About only, opening that contact; own messages get neither', () => {
    const { onOpenInfo } = renderList([
      msg({ id: 1, type: 'PRIV', conversation_key: ALICE, text: 'hi there', sender_name: null }),
      msg({ id: 2, type: 'PRIV', conversation_key: ALICE, text: 'mine', outgoing: true }),
    ]);
    expect(screen.queryByRole('button', { name: /^Message / })).toBeNull();
    const about = screen.getAllByRole('button', { name: /^About / });
    expect(about).toHaveLength(1);
    fireEvent.click(about[0]);
    expect(onOpenInfo).toHaveBeenCalledWith(ALICE, false);
  });
});

describe('shared names: route and last heard in the chooser', () => {
  it('labels routes plainly', async () => {
    const { routeLabel } = await import('../chat/SenderChooser');
    const c = (n: number) => ({ direct_path_len: n }) as Contact;
    expect(routeLabel(c(-1))).toBe('No known route');
    expect(routeLabel(c(0))).toBe('Direct');
    expect(routeLabel(c(1))).toBe('1 hop');
    expect(routeLabel(c(3))).toBe('3 hops');
  });
});
