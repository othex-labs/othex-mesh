// Othex: reply mentions and @ autocomplete for the composer.
//
// MeshCore apps mention someone as "@[Name] " (meshcore-open, the phone apps,
// the core app's renderTextWithMentions). Names are inserted exactly as the radio
// knows them, including spaces, emoji and brackets: a recipient's app pings on
// the literal "@[their name]" text, so changing the name would lose the ping.
//
// A name that holds "]" makes the closing bracket ambiguous. Our own parsers
// therefore only accept a "]" that is followed by whitespace or the end of the
// text as the end of a mention, and a mention is at most 32 characters long
// (MeshCore names are at most 32 bytes). When Reply swaps out a leading
// mention it only removes one it is sure of: a known screen name, or a plain
// "@[Name]" without brackets inside; anything else stays in the draft. Control
// characters and line breaks are never part of a name; names holding them are
// skipped.

import type { Contact, Message } from '../types';
import { CONTACT_TYPE_REPEATER, CONTACT_TYPE_ROOM } from '../types';
import { parseSenderFromText } from '../utils/messageParser';

/** Most names the picker shows at once. */
export const MENTION_LIST_LIMIT = 8;
/** MeshCore node names are at most 32 bytes; a longer "@query" is ordinary text. */
const MAX_QUERY_LENGTH = 40;
/** MeshCore advert type 4 (sensor): not a person to mention. */
const SENSOR_TYPE = 4;

// eslint-disable-next-line no-control-regex
const CONTROL_CHARS = /[\u0000-\u001f\u007f]/;
/** A plain mention (no brackets in the name) at the start, with the spaces after it. */
const LEADING_PLAIN_MENTION = /^@\[[^[\]\n]{1,32}\](?=\s|$)[ \t]*/;
/** A finished mention: "@[" up to 32 characters, then "]" before whitespace or the end. */
const FINISHED_MENTION = /^@\[[^\n]{1,32}?\](?=\s|$)/;
const FINISHED_MENTIONS = () => new RegExp(FINISHED_MENTION.source.slice(1), 'g');

export function isMentionableName(name: string | null | undefined): name is string {
  return !!name && name.trim().length > 0 && !CONTROL_CHARS.test(name);
}

export function mentionToken(name: string): string {
  return `@[${name}]`;
}

export interface TextWithCaret {
  text: string;
  caret: number;
}

/**
 * Put a reply mention for `name` at the start of the composer text, the way the
 * Communicator's REPLY chip does: a reply begun to someone else gives way to
 * this one, and whatever was typed after it stays. A mention of `name` that is
 * already in the text is never added twice. The caret goes to the end.
 * `known` (the screen names on offer) lets a leading "@[Name]" whose name
 * holds brackets be recognised; an unsure leading mention is kept, never cut.
 */
export function applyReplyMention(
  text: string,
  name: string,
  known: readonly string[] = []
): TextWithCaret {
  if (!isMentionableName(name) || text.includes(mentionToken(name))) {
    return { text, caret: text.length };
  }
  const rest = text.slice(leadingMentionLength(text, known));
  const next = `${mentionToken(name)} ${rest}`;
  return { text: next, caret: next.length };
}

/** Length of a leading mention we are sure of (plus the spaces after it), else 0. */
function leadingMentionLength(text: string, known: readonly string[]): number {
  if (!text.startsWith('@[')) return 0;
  let best = 0;
  for (const name of known) {
    const token = mentionToken(name);
    if (token.length > best && text.startsWith(token) && /^(\s|$)/.test(text.slice(token.length))) {
      best = token.length;
    }
  }
  if (best === 0) {
    const plain = LEADING_PLAIN_MENTION.exec(text);
    return plain ? plain[0].length : 0;
  }
  return best + (/^[ \t]*/.exec(text.slice(best))?.[0].length ?? 0);
}

/** [start, end) of each finished "@[Name]" in the text. */
export function mentionSpans(text: string): Array<[number, number]> {
  const spans: Array<[number, number]> = [];
  for (const m of text.matchAll(FINISHED_MENTIONS())) {
    const at = m.index ?? 0;
    if (at > 0 && !/\s/.test(text[at - 1])) continue;
    spans.push([at, at + m[0].length]);
  }
  return spans;
}

/**
 * Run `replace` (the core app's text replacement) on the text outside finished
 * mentions, so a screen name stays exactly as the radio knows it.
 */
export function replaceOutsideMentions(
  text: string,
  cursor: number,
  replace: (segment: string, cursor: number) => { text: string; cursor: number } | null
): { text: string; cursor: number } | null {
  const spans = mentionSpans(text);
  if (spans.length === 0) return replace(text, cursor);
  let out = '';
  let newCursor = cursor;
  let changed = false;
  let pos = 0;
  const run = (from: number, to: number) => {
    const segment = text.slice(from, to);
    const r = segment
      ? replace(segment, Math.min(Math.max(cursor - from, 0), segment.length))
      : null;
    if (r && r.text !== segment) {
      changed = true;
      if (cursor >= to) newCursor += r.text.length - segment.length;
      else if (cursor > from) newCursor = out.length + r.cursor;
      out += r.text;
    } else {
      out += segment;
    }
  };
  for (const [start, end] of spans) {
    run(pos, start);
    out += text.slice(start, end);
    pos = end;
  }
  run(pos, text.length);
  return changed ? { text: out, cursor: newCursor } : null;
}

export interface MentionQuery {
  /** Index of the "@" that starts the partial mention. */
  start: number;
  /** Index just past the typed part (the caret). */
  end: number;
  /** What was typed after "@" (and after "[", if typed). */
  query: string;
}

/**
 * The partial mention the caret is in, or null. A mention starts with "@" at
 * the start of the text or after whitespace, and runs to the caret on one line;
 * `end` also takes in the rest of the word after the caret, so a pick replaces
 * the whole "@word". A finished "@[Name]", a caret inside one, and a selection
 * of more than nothing are not queries.
 */
export function findMentionQuery(
  text: string,
  caret: number,
  selectionEnd: number = caret
): MentionQuery | null {
  if (caret < 0 || caret > text.length || selectionEnd !== caret) return null;
  const before = text.slice(0, caret);
  const at = before.lastIndexOf('@');
  if (at < 0) return null;
  if (at > 0 && !/\s/.test(before[at - 1])) return null;
  let query = before.slice(at + 1);
  if (query.includes('\n')) return null;
  if (query.startsWith('[')) {
    query = query.slice(1);
    // "@[Name] ..." is finished: a "]" with whitespace after it ends the mention.
    if (/\]\s/.test(query)) return null;
    // The caret is inside (or just past) a finished "@[Name]".
    const done = FINISHED_MENTION.exec(text.slice(at));
    if (done && caret - at <= done[0].length) return null;
  }
  if (/^\s/.test(query) || query.length > MAX_QUERY_LENGTH) return null;
  const rest = /^[^\s@[\]]*/.exec(text.slice(caret))?.[0] ?? '';
  return { start: at, end: caret + rest.length, query };
}

function foldCase(s: string): string {
  return s.normalize('NFKC').toLocaleLowerCase();
}

/** Strip leading emoji, symbols and punctuation so "@ro" finds "⚡️Rowan". */
function stripLeadingSymbols(s: string): string {
  return s.replace(/^[^\p{L}\p{N}]+/u, '');
}

/**
 * Names that match `query`, best first, at most `limit`. Within each rank the
 * order of `names` is kept (recent channel senders first).
 * Ranks: the name starts with it, then a word or the name past leading
 * symbols starts with it, then it appears anywhere.
 */
export function rankMentionCandidates(
  names: readonly string[],
  query: string,
  limit = MENTION_LIST_LIMIT
): string[] {
  const q = foldCase(query);
  if (!q) return names.slice(0, limit);
  const ranks: string[][] = [[], [], []];
  for (const name of names) {
    const n = foldCase(name);
    if (n.startsWith(q)) ranks[0].push(name);
    else if (ranks[1].length >= limit && ranks[2].length >= limit) continue;
    else if (
      stripLeadingSymbols(n).startsWith(q) ||
      n.split(/\s+/).some((word) => word.startsWith(q) || stripLeadingSymbols(word).startsWith(q))
    ) {
      if (ranks[1].length < limit) ranks[1].push(name);
    } else if (ranks[2].length < limit && n.includes(q)) ranks[2].push(name);
    if (ranks[0].length >= limit) break;
  }
  return [...ranks[0], ...ranks[1], ...ranks[2]].slice(0, limit);
}

/**
 * Replace the partial "@foo" at `query` with "@[Full Name] ". If a space or
 * line break already follows, no second space is added; the caret lands after
 * the space either way.
 */
export function applyMentionPick(
  text: string,
  query: Pick<MentionQuery, 'start' | 'end'>,
  name: string
): TextWithCaret {
  const after = text.slice(query.end);
  const token = mentionToken(name);
  if (/^\s/.test(after)) {
    const next = text.slice(0, query.start) + token + after;
    return { text: next, caret: query.start + token.length + 1 };
  }
  const next = `${text.slice(0, query.start)}${token} ${after}`;
  return { text: next, caret: query.start + token.length + 1 };
}

/** The sender name of an incoming channel message or room post, else null. */
export function messageSenderName(msg: Message): string | null {
  if (msg.outgoing) return null;
  if (msg.type === 'CHAN') return msg.sender_name || parseSenderFromText(msg.text).sender;
  return msg.sender_name || null; // room server posts carry their author
}

/**
 * Screen names for the @ list: senders in this conversation (most recent
 * first), then contacts the app knows (most recently heard first). Repeaters
 * and room servers are left out, and so is our own name. Each name once.
 */
const contactNameCache = new WeakMap<readonly Contact[], string[]>();

/** Contacts that are people, most recently heard first (cached per contacts array). */
function contactMentionNames(contacts: readonly Contact[]): string[] {
  const cached = contactNameCache.get(contacts);
  if (cached) return cached;
  const heard = (c: Contact) => Math.max(c.last_seen ?? 0, c.last_advert ?? 0);
  const names = contacts
    .filter(
      (c) =>
        c.type !== CONTACT_TYPE_REPEATER && c.type !== CONTACT_TYPE_ROOM && c.type !== SENSOR_TYPE
    )
    .sort((a, b) => heard(b) - heard(a))
    .map((c) => c.name)
    .filter(isMentionableName);
  contactNameCache.set(contacts, names);
  return names;
}

export function collectMentionNames(
  messages: readonly Message[],
  contacts: readonly Contact[],
  selfName?: string | null
): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  const add = (name: string | null | undefined) => {
    if (!isMentionableName(name) || name === selfName || seen.has(name)) return;
    seen.add(name);
    out.push(name);
  };

  const recent = messages
    .map((msg, index) => ({ msg, index }))
    .filter(({ msg }) => !msg.outgoing)
    .sort((a, b) => b.msg.received_at - a.msg.received_at || b.index - a.index);
  for (const { msg } of recent) add(messageSenderName(msg));

  for (const name of contactMentionNames(contacts)) add(name);
  return out;
}

/** What a row in the @ list shows next to a name. */
export interface MentionMeta {
  /** Key for the avatar (a contact or the sender's own key), else null. */
  publicKey: string | null;
  /** Newest time we heard from them (seconds), else null. */
  lastHeard: number | null;
}

/**
 * Avatar key and last heard for every name the @ list may offer: the newest
 * message from that sender here, or the contact of that name heard most recently.
 */
export function mentionDetails(
  messages: readonly Message[],
  contacts: readonly Contact[]
): Map<string, MentionMeta> {
  const out = new Map<string, MentionMeta>();
  for (const c of contacts) {
    if (!c.name) continue;
    const heard = Math.max(c.last_seen ?? 0, c.last_advert ?? 0) || null;
    const prev = out.get(c.name);
    if (!prev || (heard ?? 0) > (prev.lastHeard ?? 0))
      out.set(c.name, { publicKey: c.public_key, lastHeard: heard });
  }
  for (const msg of messages) {
    const name = messageSenderName(msg);
    if (!name) continue;
    const prev = out.get(name);
    if (prev && (prev.lastHeard ?? 0) >= msg.received_at) continue;
    out.set(name, {
      publicKey: msg.sender_key || prev?.publicKey || null,
      lastHeard: msg.received_at,
    });
  }
  return out;
}
