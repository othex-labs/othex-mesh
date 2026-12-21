// Othex: which incoming messages chime, and how.
//
// The same rules decide the server's push alerts (app/othex/push_alerts.py):
// DMs and mentions of our name are "important"; in mode "all" every other
// channel or room message chimes too; a conversation muted on this device or
// muted in the core app (channel mute) stays quiet.

import type { Message } from '../../types';
import { getMessageContentKey } from '../../utils/messageIdentity';
import type { ChimeKind } from './chime';
import type { SoundMode, SoundPrefs } from './prefs';

export type AlertKind = 'dm' | 'mention' | 'channel' | 'room';

/** At most one chime per this many milliseconds. */
export const DING_GAP_MS = 1500;
/** A message received longer ago than this is history, not news. */
export const STALE_AFTER_MS = 15 * 60 * 1000;

/** Message events the server marks as recovered history (historical decryption). */
export type LiveMessage = Message & { othex_backfill?: boolean };

const EDGE_SYMBOLS = /^[^\p{L}\p{N}]+|[^\p{L}\p{N}]+$/gu;

export function nameVariants(name: string | null | undefined): string[] {
  const full = (name ?? '').trim();
  if (!full) return [];
  const trimmed = full.replace(EDGE_SYMBOLS, '');
  return Array.from(new Set([full, trimmed].filter(Boolean).map((v) => v.toLowerCase())));
}

function escapeRegExp(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

/**
 * "@[our name]" anywhere in the text (also without the name's emoji: "@[Rowan]"
 * for "⚡️Rowan"). The bracket must end the mention: "@[Rowan]West]" names
 * someone else. Same rule as the server (app/othex/push_alerts.py).
 */
export function mentionsMe(text: string | null | undefined, myName: string | null): boolean {
  if (!text) return false;
  const lower = text.toLowerCase();
  return nameVariants(myName).some((v) =>
    new RegExp(`@\\[${escapeRegExp(v)}\\](?![\\p{L}\\p{N}\\]])`, 'u').test(lower)
  );
}

export function sameName(a: string | null | undefined, b: string | null | undefined): boolean {
  return !!a && !!b && a.trim().toLowerCase() === b.trim().toLowerCase();
}

export function messageStateKey(msg: Message): string | null {
  if (!msg.conversation_key) return null;
  return msg.type === 'PRIV'
    ? `contact-${msg.conversation_key}`
    : `channel-${msg.conversation_key}`;
}

export function classifyMessage(
  msg: Message,
  myName: string | null,
  isRoom: (key: string) => boolean
): AlertKind | null {
  if (msg.outgoing) return null;
  if (msg.type === 'CHAN') {
    // another of our radios heard our own channel send
    if (sameName(msg.sender_name, myName)) return null;
    return mentionsMe(msg.text, myName) ? 'mention' : 'channel';
  }
  if (msg.type === 'PRIV') {
    if (isRoom(msg.conversation_key)) return mentionsMe(msg.text, myName) ? 'mention' : 'room';
    return 'dm';
  }
  return null;
}

export function wantsAlert(
  kind: AlertKind | null,
  stateKey: string | null,
  rules: { mode: SoundMode; muted: string[] }
): boolean {
  if (!kind || !stateKey) return false;
  if (rules.muted.includes(stateKey)) return false;
  if (rules.mode === 'important') return kind === 'dm' || kind === 'mention';
  return true;
}

export interface ChimeInputs {
  prefs: SoundPrefs;
  myName: string | null;
  isRoom: (key: string) => boolean;
  /** The core app's channel mute ("hide unread counts and suppress all notifications"). */
  isChannelMuted: (key: string) => boolean;
  isBlocked: (msg: Message) => boolean;
  /** A system notification with its own sound will show on this device for it. */
  systemAlertCovers: (msg: Message, kind: AlertKind) => boolean;
  nowMs: number;
}

/** The chime for one live message, before duplicate and rate checks; null = stay quiet. */
export function chimeFor(msg: LiveMessage, inputs: ChimeInputs): ChimeKind | null {
  if (msg.othex_backfill) return null;
  if (
    typeof msg.received_at === 'number' &&
    msg.received_at * 1000 < inputs.nowMs - STALE_AFTER_MS
  ) {
    return null;
  }
  if (inputs.isBlocked(msg)) return null;
  const kind = classifyMessage(msg, inputs.myName, inputs.isRoom);
  if (!kind) return null;
  if (msg.type === 'CHAN' && inputs.isChannelMuted(msg.conversation_key)) return null;
  if (!inputs.prefs.enabled) return null;
  if (!wantsAlert(kind, messageStateKey(msg), inputs.prefs)) return null;
  if (inputs.systemAlertCovers(msg, kind)) return null;
  return kind === 'dm' || kind === 'mention' ? 'important' : 'normal';
}

/** Duplicate and burst guard: one chime per message, at most one per gap. */
export class ChimeGate {
  private readonly seen = new Map<string, true>();
  private lastChime = -Infinity;

  constructor(
    private readonly gapMs = DING_GAP_MS,
    private readonly maxSeen = 600
  ) {}

  /** True the first time a message (by id or by content) comes by; remembers it. */
  firstSighting(msg: Message): boolean {
    const keys = [`id:${msg.type}:${msg.id}`, `c:${getMessageContentKey(msg)}`];
    const seenBefore = keys.some((k) => this.seen.has(k));
    for (const k of keys) {
      this.seen.delete(k);
      this.seen.set(k, true);
    }
    while (this.seen.size > this.maxSeen) {
      const oldest = this.seen.keys().next().value as string;
      this.seen.delete(oldest);
    }
    return !seenBefore;
  }

  /** True when a chime may play now; counts it. */
  take(nowMs: number): boolean {
    if (nowMs - this.lastChime < this.gapMs) return false;
    this.lastChime = nowMs;
    return true;
  }
}
