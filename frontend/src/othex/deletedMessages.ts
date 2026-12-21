/**
 * Othex: messages deleted from the archive (our own sends only).
 *
 * The mesh cannot unsend, so a delete removes the message from this app's
 * archive only. The server keeps it for 24 h so Undo works, and leaves it out
 * of every list it serves. This store hides it in lists this browser already
 * holds: at once on this device, and on every other open device through the
 * `othex_message_deleted` / `othex_message_restored` websocket events.
 */
import { useMemo, useSyncExternalStore } from 'react';

import type { Message } from '../types';
import type { OthexRadiosState } from './radioChoice';

export const DELETED_URL = './api/othex/messages';
export const DELETED_TOAST =
  "Removed from your archive. It already went out on the mesh and can't be unsent.";
export const UNDO_SECONDS = 10;

type Listener = () => void;

/** id -> purge time (server clock, seconds) or null while the server has not answered yet */
const hidden = new Map<number, number | null>();
/** id -> the change counter at its last local change; a reply older than that is stale */
const changedAt = new Map<number, number>();
const listeners = new Set<Listener>();
let version = 0;
let changes = 0;

function emit(): void {
  version += 1;
  for (const fn of listeners) fn();
}

function touch(id: number): number {
  changes += 1;
  changedAt.set(id, changes);
  return changes;
}

export function subscribeDeleted(fn: Listener): () => void {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

function getVersion(): number {
  return version;
}

export function isHidden(id: number): boolean {
  return hidden.has(id);
}

export function markDeleted(id: number, purgeAt: number | null = null): void {
  if (!Number.isFinite(id)) return;
  touch(id);
  const next = purgeAt ?? hidden.get(id) ?? null;
  if (hidden.has(id) && hidden.get(id) === next) return;
  hidden.set(id, next);
  emit();
}

export function markRestored(id: number): void {
  touch(id);
  if (!hidden.delete(id)) return;
  emit();
}

/**
 * On load and after a reconnect: take the server's list. Listed or purged ids
 * stay hidden; ids this browser hid that the server lists in neither were
 * restored elsewhere and show again. Anything changed here while the request
 * was out keeps its newer local state.
 */
export async function syncDeleted(): Promise<void> {
  const asOf = changes;
  let body: { ids?: unknown; purge_at?: unknown; purged?: unknown; now?: unknown };
  try {
    const res = await fetch(`${DELETED_URL}/deleted`, { credentials: 'same-origin' });
    if (!res.ok) return;
    body = (await res.json()) as typeof body;
  } catch {
    return;
  }
  const numbers = (v: unknown) => (Array.isArray(v) ? v.map(Number).filter(Number.isFinite) : []);
  const listed = new Set(numbers(body.ids));
  const purged = new Set(numbers(body.purged));
  const purgeAt = (body.purge_at ?? {}) as Record<string, unknown>;
  const serverNow = typeof body.now === 'number' ? body.now : Date.now() / 1000;
  const fresh = (id: number) => (changedAt.get(id) ?? 0) <= asOf;
  let changed = false;
  for (const [id, at] of hidden) {
    if (listed.has(id) || purged.has(id) || !fresh(id)) continue;
    // the purge log is kept a week; past that a passed purge time still means gone
    if (at !== null && serverNow >= at) continue;
    hidden.delete(id);
    changed = true;
  }
  for (const id of [...listed, ...purged]) {
    if (!fresh(id)) continue;
    const at = typeof purgeAt[String(id)] === 'number' ? (purgeAt[String(id)] as number) : null;
    if (!hidden.has(id) || (at !== null && hidden.get(id) !== at)) {
      hidden.set(id, at ?? hidden.get(id) ?? null);
      changed = true;
    }
  }
  if (changed) emit();
}

class DeleteCallError extends Error {
  constructor(
    message: string,
    readonly status: number
  ) {
    super(message);
  }
}

async function call(path: string, method: string): Promise<Record<string, unknown>> {
  const res = await fetch(`${DELETED_URL}/${path}`, {
    method,
    credentials: 'same-origin',
  });
  let body: Record<string, unknown> = {};
  try {
    body = (await res.json()) as Record<string, unknown>;
  } catch {
    // keep the empty body
  }
  if (!res.ok) {
    const detail = typeof body.detail === 'string' ? body.detail : `HTTP ${res.status}`;
    throw new DeleteCallError(detail, res.status);
  }
  return body;
}

/** Hide at once, then ask the server. Unhides again if the server says no. */
export async function deleteMessage(id: number): Promise<void> {
  markDeleted(id);
  const mine = changedAt.get(id);
  try {
    const body = await call(String(id), 'DELETE');
    if (changedAt.get(id) === mine && typeof body.purge_at === 'number') {
      hidden.set(id, body.purge_at);
    }
  } catch (err) {
    // an Undo or a live event since then is newer: leave it alone
    if (changedAt.get(id) === mine) markRestored(id);
    throw err;
  }
}

/** Undo: show at once, then ask the server. Hides again if the server says no. */
export async function restoreMessage(id: number): Promise<Message | null> {
  const purgeAt = hidden.get(id) ?? null;
  markRestored(id);
  const mine = changedAt.get(id);
  try {
    const body = await call(`${id}/restore`, 'POST');
    return (body.message as Message | undefined) ?? null;
  } catch (err) {
    // 409: not deleted any more (restored on another device): that is what we wanted
    if (err instanceof DeleteCallError && err.status === 409) return null;
    if (changedAt.get(id) === mine) markDeleted(id, purgeAt);
    throw err;
  }
}

/** Websocket: another device (or this one) deleted or restored a message. */
export function applyDeletedEvent(rawType: string, data: unknown): number | null {
  const d = (data ?? {}) as { message_id?: unknown; purge_at?: unknown };
  const id = Number(d.message_id);
  if (!Number.isFinite(id)) return null;
  if (rawType === 'othex_message_deleted') {
    markDeleted(id, typeof d.purge_at === 'number' ? d.purge_at : null);
    return id;
  }
  if (rawType === 'othex_message_restored') {
    markRestored(id);
    return id;
  }
  return null;
}

export function isDeletedEvent(rawType: string | undefined): boolean {
  return rawType === 'othex_message_deleted' || rawType === 'othex_message_restored';
}

/** Messages (or search results) minus the ones deleted on this or another device. */
export function useOthexVisibleMessages<T extends { id: number }>(messages: T[]): T[] {
  const v = useSyncExternalStore(subscribeDeleted, getVersion, getVersion);
  return useMemo(() => {
    void v; // recompute when the store changes
    if (hidden.size === 0) return messages;
    const kept = messages.filter((m) => !hidden.has(m.id));
    return kept.length === messages.length ? messages : kept;
  }, [messages, v]);
}

/**
 * Sent by us (same rules as the server): outgoing, or a copy stored by another
 * of our radios, proven by its key. A matching name alone never counts: anyone
 * can take our name on a channel.
 */
export function isOwnMessage(msg: Message, radios: OthexRadiosState | null): boolean {
  if (msg.outgoing) return true;
  const list = radios?.radios ?? [];
  const keys = new Set(list.map((r) => (r.pubkey ?? '').toLowerCase()).filter(Boolean));
  const senderKey = (msg.sender_key ?? '').toLowerCase();
  if (senderKey) return keys.has(senderKey);
  return msg.type === 'PRIV' && keys.has((msg.conversation_key ?? '').toLowerCase());
}

export function resetDeletedForTests(): void {
  hidden.clear();
  changedAt.clear();
  changes = 0;
  emit();
}
