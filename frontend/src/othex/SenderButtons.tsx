// Othex: "Message <Name>" and "About <Name>" icon buttons next to Copy and Reply.

import { useState, type MouseEvent } from 'react';
import { Info, MessageCircle } from 'lucide-react';

import { toast } from '../components/ui/sonner';
import { cn } from '@/lib/utils';
import type { Contact, Message } from '../types';
import { CONTACT_TYPE_REPEATER, CONTACT_TYPE_ROOM } from '../types';
import { isPrefixOnlyContact } from '../utils/pubkey';
import { SenderChooser } from './chat/SenderChooser';

export const DM_UNKNOWN_HINT = "Not in your contacts yet. Their advert hasn't been heard.";

const CONTACT_TYPE_SENSOR = 4;
const FULL_KEY_LENGTH = 64;

/** Someone you can open a direct chat with (not a repeater, room server or sensor). */
function canChat(c: Contact): boolean {
  return (
    c.type !== CONTACT_TYPE_REPEATER &&
    c.type !== CONTACT_TYPE_ROOM &&
    c.type !== CONTACT_TYPE_SENSOR
  );
}

function lastHeard(c: Contact): number {
  return Math.max(c.last_seen ?? 0, c.last_advert ?? 0);
}

function mostRecent(list: Contact[]): Contact | null {
  let best: Contact | null = null;
  for (const c of list) if (!best || lastHeard(c) > lastHeard(best)) best = c;
  return best;
}

/**
 * The contact behind a message sender. A full sender key decides on its own
 * (a same-named contact with another key is someone else). A key prefix is
 * matched against every contact first, so a clash with a repeater stays
 * ambiguous instead of quietly picking the other one. Otherwise an exact name
 * match among chat contacts with a full key; with several, the most recently
 * heard.
 */
export function resolveSenderContact(
  contacts: Contact[],
  senderKey: string | null | undefined,
  name: string | null | undefined
): Contact | null {
  const key = (senderKey ?? '').toLowerCase();
  if (key.length >= FULL_KEY_LENGTH) {
    const exact = contacts.find((c) => c.public_key.toLowerCase() === key);
    return exact && canChat(exact) ? exact : null;
  }
  const full = contacts.filter((c) => !isPrefixOnlyContact(c.public_key));
  if (key) {
    const byKey = full.filter((c) => c.public_key.toLowerCase().startsWith(key));
    const named = name ? byKey.filter((c) => c.name === name) : [];
    const pick = named.length > 0 ? mostRecent(named) : byKey.length === 1 ? byKey[0] : null;
    return pick && canChat(pick) ? pick : null;
  }
  if (!name) return null;
  return mostRecent(full.filter((c) => canChat(c) && c.name === name));
}

/**
 * Every chat contact a sender could be, most recently heard first. More than
 * one means the name is shared and the user picks (never a silent guess).
 */
export function senderCandidates(
  contacts: Contact[],
  senderKey: string | null | undefined,
  name: string | null | undefined
): Contact[] {
  const key = (senderKey ?? '').toLowerCase();
  const byRecent = (list: Contact[]) => [...list].sort((a, b) => lastHeard(b) - lastHeard(a));
  if (key.length < FULL_KEY_LENGTH) {
    const full = contacts.filter((c) => !isPrefixOnlyContact(c.public_key) && canChat(c));
    const same = full.filter(
      (c) => c.name === name && (!key || c.public_key.toLowerCase().startsWith(key))
    );
    if (name && same.length > 1) return byRecent(same);
  }
  const one = resolveSenderContact(contacts, senderKey, name);
  return one ? [one] : [];
}

export interface SenderActions {
  /**
   * null: no Message button. contact null: shown disabled with DM_UNKNOWN_HINT.
   * choices (two or more): the name is shared; Message asks which one.
   */
  dm: { name: string; contact: Contact | null; choices?: Contact[] } | null;
  /** null: no About button. key: what the contact info pane opens. */
  info: { name: string; key: string; fromChannel: boolean } | null;
}

/**
 * Which sender buttons a message gets. Incoming channel and room-server
 * messages: Message and About. Incoming DMs: About only (you are already in
 * the chat). Our own messages: neither.
 */
export function senderActions(
  msg: Message,
  opts: {
    contacts: Contact[];
    isRoomServer: boolean;
    /** channel or room sender name (never a key fallback) */
    senderName: string | null;
    /** what the message header shows (the contact name in a DM) */
    displayName: string;
    /** ours (isOwnMessage): also a copy another of our radios stored */
    own?: boolean;
  }
): SenderActions {
  if (msg.outgoing || opts.own) return { dm: null, info: null };
  if (msg.type === 'PRIV' && !opts.isRoomServer) {
    if (!msg.conversation_key) return { dm: null, info: null };
    return {
      dm: null,
      info: { name: opts.displayName, key: msg.conversation_key, fromChannel: false },
    };
  }
  const name = opts.senderName;
  const key = msg.sender_key || null;
  if (!name && !key) return { dm: null, info: null }; // corrupt or unattributed
  const label = name ?? key!.slice(0, 8);
  const contact = resolveSenderContact(opts.contacts, key, name);
  const choices = senderCandidates(opts.contacts, key, name);
  return {
    dm: choices.length > 1 ? { name: label, contact, choices } : { name: label, contact },
    info: {
      name: label,
      // the pane the avatar used to open: the contact, else its key, else the name-only view
      key: contact?.public_key ?? key ?? `name:${name}`,
      fromChannel: true,
    },
  };
}

const ICON_BUTTON = cn(
  // full 44px boxes side by side: no overlap, so an icon's edge never taps its neighbor
  'inline-flex h-11 w-11 -my-3 flex-shrink-0 items-center justify-center rounded-md',
  'text-muted-foreground opacity-60 transition-colors',
  'focus-visible:opacity-100 focus-visible:text-primary',
  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring'
);
const ICON_ENABLED = 'hover:opacity-100 hover:text-primary active:opacity-100 active:text-primary';

/** Message and About icon buttons; 44px tap targets, icon only, names in labels. */
export function SenderButtons({
  actions,
  onOpenDm,
  onOpenInfo,
}: {
  actions: SenderActions;
  onOpenDm?: (contact: Contact) => void;
  onOpenInfo?: (key: string, fromChannel: boolean) => void;
}) {
  const { dm, info } = actions;
  const [choosing, setChoosing] = useState(false);
  const showDm = !!dm && !!onOpenDm;
  const showInfo = !!info && !!onOpenInfo;
  if (!showDm && !showInfo) return null;
  const dmReady = !!dm?.contact;
  const onDm = (e: MouseEvent) => {
    e.stopPropagation();
    if (dm?.choices && dm.choices.length > 1) setChoosing(true);
    else if (dm?.contact) onOpenDm?.(dm.contact);
    else toast(DM_UNKNOWN_HINT, { id: 'othex-dm-unknown' }); // a tap still explains why
  };
  const onInfo = (e: MouseEvent) => {
    e.stopPropagation();
    if (info) onOpenInfo?.(info.key, info.fromChannel);
  };
  return (
    <>
      {showDm && (
        <button
          type="button"
          onClick={onDm}
          aria-label={`Message ${dm.name}`}
          aria-disabled={dmReady ? undefined : true}
          aria-description={dmReady ? undefined : DM_UNKNOWN_HINT}
          title={dmReady ? `Message ${dm.name}` : DM_UNKNOWN_HINT}
          data-othex-dm={dmReady ? '' : 'unknown'}
          className={cn(ICON_BUTTON, dmReady ? ICON_ENABLED : 'cursor-not-allowed opacity-30')}
        >
          <MessageCircle className="h-3.5 w-3.5" aria-hidden="true" />
        </button>
      )}
      {showDm && dm.choices && dm.choices.length > 1 && (
        <SenderChooser
          name={dm.name}
          choices={dm.choices}
          open={choosing}
          onOpenChange={setChoosing}
          onPick={(c) => onOpenDm?.(c)}
        />
      )}
      {showInfo && (
        <button
          type="button"
          onClick={onInfo}
          aria-label={`About ${info.name}`}
          title={`About ${info.name}`}
          data-othex-info=""
          className={cn(ICON_BUTTON, ICON_ENABLED)}
        >
          <Info className="h-3.5 w-3.5" aria-hidden="true" />
        </button>
      )}
    </>
  );
}
