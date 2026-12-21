// Othex: quoted replies. A message that starts with "@[Name]" shows the line it
// answers above its text. Our own replies remember exactly which message they
// answered (kept small, in this browser, by the id of the message we sent); for
// others the nearest earlier message from Name is used. Nothing changes on air.
// Conversations are named by their short storage id, never by the channel key.

import type { Message } from '../../types';
import { parseSenderFromText } from '../../utils/messageParser';
import { replyExcerpt } from './drafts';
import { shortId } from './storageId';

/** Old store, keyed "type:<channel key>\ntext"; moved over on first load. */
export const LEGACY_QUOTES_KEY = 'othex_reply_quotes_v1';
export const QUOTES_STORAGE_KEY = 'othex_reply_quotes_v2';
const MAX_QUOTES = 200;
/** How far back an incoming reply looks for the message it answers. */
export const QUOTE_LOOKBACK = 300;

export interface Quote {
  name: string;
  excerpt: string;
  messageId: number | null;
}

let cache: Record<string, Quote> | null = null;

function isQuote(v: unknown): v is Quote {
  const q = v as Quote | null;
  return !!q && typeof q.name === 'string' && typeof q.excerpt === 'string';
}

function readStore(key: string): Record<string, unknown> | null {
  try {
    const raw = window.localStorage.getItem(key);
    const parsed = raw ? (JSON.parse(raw) as unknown) : null;
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed)
      ? (parsed as Record<string, unknown>)
      : null;
  } catch {
    return null;
  }
}

function load(): Record<string, Quote> {
  if (cache) return cache;
  cache = {};
  for (const [k, v] of Object.entries(readStore(QUOTES_STORAGE_KEY) ?? {})) {
    if (isQuote(v)) cache[k] = v;
  }
  // Old entries knew only the conversation and text; they keep working by text,
  // with the conversation hashed.
  const legacy = readStore(LEGACY_QUOTES_KEY);
  if (legacy) {
    for (const [k, v] of Object.entries(legacy)) {
      const nl = k.indexOf('\n');
      if (nl <= 0 || !isQuote(v)) continue;
      const key = textKey(shortId(k.slice(0, nl)), k.slice(nl + 1));
      if (!(key in cache)) cache[key] = v;
    }
    save();
    try {
      window.localStorage.removeItem(LEGACY_QUOTES_KEY);
    } catch {
      // ignore
    }
  }
  return cache;
}

function save(): void {
  const map = load();
  const keys = Object.keys(map);
  for (let i = 0; i < keys.length - MAX_QUOTES; i++) delete map[keys[i]];
  try {
    window.localStorage.setItem(QUOTES_STORAGE_KEY, JSON.stringify(map));
  } catch {
    // ignore
  }
}

function idKey(messageId: number): string {
  return `id:${messageId}`;
}

function textKey(conversation: string, text: string): string {
  return `${conversation}\n${text.trim()}`;
}

/**
 * Remember what a reply we sent was answering. `messageId` is the id the server
 * gave the sent message; without one the conversation and text stand in.
 */
export function recordSentQuote(
  conversation: string,
  messageId: number | null,
  text: string,
  quote: Quote
): void {
  const map = load();
  const key = messageId != null ? idKey(messageId) : textKey(conversation, text);
  delete map[key];
  map[key] = quote;
  save();
}

/** What our sent message answered: by its id first, else (older entries) by text. */
export function sentQuote(
  conversation: string,
  messageId: number | null,
  text: string
): Quote | null {
  const map = load();
  if (messageId != null && map[idKey(messageId)]) return map[idKey(messageId)];
  return map[textKey(conversation, text)] ?? null;
}

/** The "@[Name]" a message body starts with, or null. */
export function leadingMention(body: string): string | null {
  const m = /^@\[([^\]]+)\]/.exec(body.trimStart());
  return m ? m[1] : null;
}

/** Body of a message without the channel "Sender: " prefix. */
export function messageBody(msg: Pick<Message, 'type' | 'text'>): string {
  return msg.type === 'CHAN' ? parseSenderFromText(msg.text).content : msg.text;
}

function senderOf(msg: Message): string | null {
  if (msg.type === 'CHAN') return msg.sender_name || parseSenderFromText(msg.text).sender;
  return msg.sender_name || null;
}

/**
 * Quote for messages[index] when its body starts with "@[Name]". `ownNames` are
 * the names our radios send with, so a reply to us quotes our own last message.
 */
export function findQuote(
  messages: readonly Message[],
  index: number,
  conversation: string,
  ownNames: readonly string[] = []
): Quote | null {
  const msg = messages[index];
  if (!msg) return null;
  const body = messageBody(msg);
  const name = leadingMention(body);
  if (!name) return null;
  if (msg.outgoing) {
    const saved = sentQuote(conversation, msg.id, body);
    if (saved) return saved;
  }
  const toUs = ownNames.includes(name);
  const stop = Math.max(0, index - QUOTE_LOOKBACK);
  for (let i = index - 1; i >= stop; i--) {
    const prev = messages[i];
    const match = toUs ? prev.outgoing : !prev.outgoing && senderOf(prev) === name;
    if (!match) continue;
    const excerpt = replyExcerpt(messageBody(prev));
    if (!excerpt) continue;
    return { name, excerpt, messageId: prev.id };
  }
  return null;
}

/** Test helper. */
export function resetQuotesForTest(): void {
  cache = null;
}
