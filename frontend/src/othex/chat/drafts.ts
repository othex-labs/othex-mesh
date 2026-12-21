// Othex: one draft per conversation (text, the message being replied to, and an
// image waiting in the send-an-image sheet). Text and reply are small and kept in
// localStorage, so they survive a reload or a sign-in after the session ran out.
// A picked image (a File) stays in memory only.
//
// Each conversation is its own record ("othex_draft_v2:<id>", the id a short hash,
// never the channel key), so two tabs never overwrite each other's drafts; the
// browser's storage event brings the other tab's edits in.

import { useSyncExternalStore } from 'react';

import { conversationStorageId } from './storageId';

/** Old single-record store (keys held channel secrets); moved over on first load. */
export const LEGACY_DRAFTS_KEY = 'othex_drafts_v1';
export const DRAFT_RECORD_PREFIX = 'othex_draft_v2:';
/** Longest draft text kept (characters). A radio message is far shorter. */
export const MAX_DRAFT_TEXT = 2000;
/** Most drafts kept; the oldest edited go first. */
export const MAX_DRAFTS = 60;
/** Text-only edits reach the chat list this often at most (the "Draft:" line). */
export const DRAFT_PREVIEW_DELAY_MS = 250;

export interface DraftReply {
  /** Sender's screen name (the "@[Name]" the reply starts with). */
  name: string;
  /** Message replied to, when known. */
  messageId: number | null;
  /** First words of that message, shown above the composer and in the bubble. */
  excerpt: string;
}

export interface Draft {
  text: string;
  reply: DraftReply | null;
  updatedAt: number;
}

type Listener = () => void;
type RestoreListener = (text: string, reply: DraftReply | null) => void;

let drafts: Map<string, Draft> | null = null;
const images = new Map<string, File>();
const listeners = new Set<Listener>();
const restoreListeners = new Map<string, Set<RestoreListener>>();
/** Draft id -> text shown in the chat list ('' for a reply or image only). */
let previewSnapshot: ReadonlyMap<string, string> = new Map();
let previewTimer: ReturnType<typeof setTimeout> | null = null;
let storageListening = false;

/** Storage id of a conversation's draft (a short hash, safe to keep). */
export function draftKey(type: string, id: string): string {
  return conversationStorageId(type, id);
}

function storage(): Storage | null {
  try {
    return typeof window !== 'undefined' ? window.localStorage : null;
  } catch {
    return null;
  }
}

function isDraft(value: unknown): value is Draft {
  if (!value || typeof value !== 'object') return false;
  const d = value as Record<string, unknown>;
  if (typeof d.text !== 'string' || typeof d.updatedAt !== 'number') return false;
  if (d.reply === null || d.reply === undefined) return true;
  const r = d.reply as Record<string, unknown>;
  return (
    typeof r.name === 'string' &&
    typeof r.excerpt === 'string' &&
    (r.messageId === null || typeof r.messageId === 'number')
  );
}

function parseDraft(raw: string | null): Draft | null {
  if (!raw) return null;
  try {
    const value = JSON.parse(raw) as unknown;
    return isDraft(value) ? { ...value, reply: value.reply ?? null } : null;
  } catch {
    return null;
  }
}

function writeRecord(store: Storage, key: string, draft: Draft | null): void {
  try {
    if (draft) store.setItem(DRAFT_RECORD_PREFIX + key, JSON.stringify(draft));
    else store.removeItem(DRAFT_RECORD_PREFIX + key);
  } catch {
    // Storage full or off: the draft still lives for this page.
  }
}

/** Move 1.1-beta drafts (keyed "type:id") to hashed records, then drop the old store. */
function migrateLegacy(store: Storage): void {
  let raw: string | null = null;
  try {
    raw = store.getItem(LEGACY_DRAFTS_KEY);
  } catch {
    return;
  }
  if (raw === null) return;
  try {
    const parsed = JSON.parse(raw) as unknown;
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
      for (const [key, value] of Object.entries(parsed as Record<string, unknown>)) {
        const sep = key.indexOf(':');
        if (sep <= 0 || !isDraft(value)) continue;
        const id = draftKey(key.slice(0, sep), key.slice(sep + 1));
        if (store.getItem(DRAFT_RECORD_PREFIX + id) === null) {
          writeRecord(store, id, { ...value, reply: value.reply ?? null });
        }
      }
    }
  } catch {
    // Unreadable drafts are dropped, never fatal.
  }
  try {
    store.removeItem(LEGACY_DRAFTS_KEY);
  } catch {
    // ignore
  }
}

function load(): Map<string, Draft> {
  if (drafts) return drafts;
  drafts = new Map();
  const store = storage();
  if (store) {
    migrateLegacy(store);
    const found: [string, Draft][] = [];
    try {
      for (let i = 0; i < store.length; i++) {
        const key = store.key(i);
        if (!key?.startsWith(DRAFT_RECORD_PREFIX)) continue;
        const d = parseDraft(store.getItem(key));
        if (d) found.push([key.slice(DRAFT_RECORD_PREFIX.length), d]);
      }
    } catch {
      // ignore
    }
    found.sort((a, b) => a[1].updatedAt - b[1].updatedAt);
    for (const [key, d] of found) drafts.set(key, d);
  }
  listenToOtherTabs();
  previewSnapshot = buildPreviews();
  return drafts;
}

/** Another tab saved or dropped a draft: take it in (its record only). */
function onStorage(e: StorageEvent): void {
  if (!drafts) return;
  if (e.key === null) {
    drafts = null;
    load();
    publish(true);
    return;
  }
  if (!e.key.startsWith(DRAFT_RECORD_PREFIX)) return;
  const key = e.key.slice(DRAFT_RECORD_PREFIX.length);
  const d = parseDraft(e.newValue);
  drafts.delete(key);
  if (d) drafts.set(key, d);
  publish(true);
}

function listenToOtherTabs(): void {
  if (storageListening || typeof window === 'undefined') return;
  storageListening = true;
  window.addEventListener('storage', onStorage);
}

function buildPreviews(): ReadonlyMap<string, string> {
  const next = new Map<string, string>();
  for (const [key, d] of drafts ?? []) if (d.text.trim() || d.reply) next.set(key, d.text);
  for (const key of images.keys()) if (!next.has(key)) next.set(key, '');
  return next;
}

function sameKeys(a: ReadonlyMap<string, string>, b: ReadonlyMap<string, string>): boolean {
  if (a.size !== b.size) return false;
  for (const k of a.keys()) if (!b.has(k)) return false;
  return true;
}

function flushPreviews(): void {
  if (previewTimer !== null) {
    clearTimeout(previewTimer);
    previewTimer = null;
  }
  previewSnapshot = buildPreviews();
  listeners.forEach((l) => l());
}

/**
 * Tell the chat list. A draft appearing or going shows at once; text edits are
 * gathered so typing does not redraw the list on every key.
 */
function publish(now = false): void {
  const next = buildPreviews();
  if (now || !sameKeys(next, previewSnapshot)) {
    flushPreviews();
    return;
  }
  if (previewTimer === null) previewTimer = setTimeout(flushPreviews, DRAFT_PREVIEW_DELAY_MS);
}

export function getDraft(key: string): Draft | null {
  return load().get(key) ?? null;
}

/** Save text and reply for a conversation. Empty text with no reply removes it. */
export function saveDraft(key: string, text: string, reply: DraftReply | null): void {
  const map = load();
  const store = storage();
  const trimmedText = text.slice(0, MAX_DRAFT_TEXT);
  if (!trimmedText.trim() && !reply) {
    if (map.delete(key)) {
      if (store) writeRecord(store, key, null);
      publish();
    }
    return;
  }
  const prev = map.get(key);
  if (prev && prev.text === trimmedText && sameReply(prev.reply, reply)) return;
  const draft = { text: trimmedText, reply, updatedAt: Date.now() };
  map.delete(key);
  map.set(key, draft);
  if (store) writeRecord(store, key, draft);
  while (map.size > MAX_DRAFTS) {
    const oldest = map.keys().next().value as string;
    map.delete(oldest);
    if (store) writeRecord(store, oldest, null);
  }
  publish();
}

function sameReply(a: DraftReply | null, b: DraftReply | null): boolean {
  if (a === b) return true;
  if (!a || !b) return false;
  return a.name === b.name && a.messageId === b.messageId && a.excerpt === b.excerpt;
}

/** Drop the draft after its message went out (text, reply and any waiting image). */
export function clearDraft(key: string): void {
  const map = load();
  const had = map.delete(key);
  const hadImage = images.delete(key);
  if (had) {
    const store = storage();
    if (store) writeRecord(store, key, null);
  }
  if (had || hadImage) publish();
}

// A draft whose send is still out is kept in storage (until it went out), but a
// composer that opens meanwhile starts empty so it cannot be sent twice. The text
// as sent is kept aside too: if the send fails it comes back, even when the
// composer was reopened and something new was typed meanwhile.
const pending = new Map<string, { text: string; reply: DraftReply | null }>();

/** Draft to show in a composer that opens now. */
export function draftForComposer(key: string): Draft | null {
  return pending.has(key) ? null : getDraft(key);
}

export function beginSend(key: string, text?: string, reply?: DraftReply | null): void {
  const d = getDraft(key);
  pending.set(key, { text: text ?? d?.text ?? '', reply: reply ?? d?.reply ?? null });
}

/** A composer for `key` hears when a failed send puts its text back. */
export function onDraftRestored(key: string, listener: RestoreListener): () => void {
  let set = restoreListeners.get(key);
  if (!set) restoreListeners.set(key, (set = new Set()));
  set.add(listener);
  return () => {
    set.delete(listener);
    if (!set.size) restoreListeners.delete(key);
  };
}

/**
 * The send finished. On success the draft goes, unless it was edited since
 * (a composer reopened meanwhile and typed something new). On failure the text
 * as sent comes back; anything typed since stays after it.
 */
export function settleSend(key: string, sentText: string, ok: boolean): void {
  const snapshot = pending.get(key);
  pending.delete(key);
  if (ok) {
    const d = getDraft(key);
    if (!d || d.text.trim() === sentText.trim()) clearDraft(key);
    return;
  }
  if (!snapshot || !snapshot.text.trim()) return;
  const current = getDraft(key);
  const now = current?.text ?? '';
  if (now.trim() === snapshot.text.trim()) return;
  const text = now.trim() ? `${snapshot.text.trimEnd()}\n${now}` : snapshot.text;
  const reply = current?.reply ?? snapshot.reply;
  saveDraft(key, text, reply);
  restoreListeners.get(key)?.forEach((l) => l(text, reply));
}

export function getDraftImage(key: string): File | null {
  return images.get(key) ?? null;
}

export function setDraftImage(key: string, file: File | null): void {
  if (file) images.set(key, file);
  else if (!images.delete(key)) return;
  publish();
}

function subscribe(listener: Listener): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function getPreviews(): ReadonlyMap<string, string> {
  load();
  return previewSnapshot;
}

/** Draft id -> its text, for every conversation holding a draft (the chat list's "Draft:" line). */
export function useDraftPreviews(): ReadonlyMap<string, string> {
  return useSyncExternalStore(subscribe, getPreviews, getPreviews);
}

/** First ~60 characters of a message, on one line, for a quoted reply. */
export function replyExcerpt(text: string, max = 60): string {
  const flat = text.replace(/\s+/g, ' ').trim();
  if (flat.length <= max) return flat;
  return `${flat.slice(0, max - 1).trimEnd()}…`;
}

/** Test helper: forget everything held in memory (storage is left alone). */
export function resetDraftsForTest(): void {
  drafts = null;
  images.clear();
  pending.clear();
  if (previewTimer !== null) clearTimeout(previewTimer);
  previewTimer = null;
  previewSnapshot = new Map();
  listeners.clear();
  restoreListeners.clear();
}
