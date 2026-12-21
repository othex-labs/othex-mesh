// Othex: the last message of every conversation, for the chat list's preview
// line. Loaded once (and again after a reconnect), then kept current from the
// messages the websocket brings. A deleted preview message triggers a reload,
// so the line falls back to the message before it. A reload's answer wins, except
// for messages that came in while it was out (a block, for one, removes a line).

import { useSyncExternalStore } from 'react';

import type { Message } from '../../types';
import { getStateKey } from '../../utils/conversationState';
import { isHidden, subscribeDeleted } from '../deletedMessages';

export const PREVIEWS_URL = './api/othex/chats/previews';
const PREVIEW_CHARS = 140;

export interface ChatPreview {
  id: number;
  type: string;
  text: string;
  outgoing: boolean;
  sender_name: string | null;
  received_at: number;
}

type Listener = () => void;

let previews: Record<string, ChatPreview> = {};
const listeners = new Set<Listener>();
let inflight: Promise<void> | null = null;
let followUp: Promise<void> | null = null;
let resyncTimer: number | undefined;
/** Counts notePreview calls; noted[key] = the count when that key last changed. */
let noteSeq = 0;
const noted = new Map<string, number>();

function emit(): void {
  for (const fn of listeners) fn();
}

function subscribe(fn: Listener): () => void {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

function getSnapshot(): Record<string, ChatPreview> {
  return previews;
}

export function usePreviews(): Record<string, ChatPreview> {
  return useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
}

function newer(
  a: Pick<ChatPreview, 'id' | 'received_at'>,
  b: Pick<ChatPreview, 'id' | 'received_at'>
): boolean {
  return a.received_at > b.received_at || (a.received_at === b.received_at && a.id > b.id);
}

function stateKeyOf(msg: Pick<Message, 'type' | 'conversation_key'>): string | null {
  if (!msg.conversation_key) return null;
  if (msg.type === 'CHAN') return getStateKey('channel', msg.conversation_key);
  if (msg.type === 'PRIV') return getStateKey('contact', msg.conversation_key);
  return null;
}

/** Load all previews from the server (once at a time; a call while one is out
 *  runs one more after it, so a change made meanwhile is never answered stale). */
export function syncPreviews(): Promise<void> {
  if (inflight) {
    followUp ??= inflight.then(() => {
      followUp = null;
      return syncPreviews();
    });
    return followUp;
  }
  const startedAt = noteSeq;
  inflight = (async () => {
    try {
      const res = await fetch(PREVIEWS_URL, { credentials: 'same-origin' });
      if (!res.ok) return;
      const body = (await res.json()) as { previews?: Record<string, ChatPreview> };
      if (body.previews && typeof body.previews === 'object') {
        // Messages that arrived while the request was out stay, when newer.
        // Anything older than the request is the server's call (it drops blocked
        // senders and deleted messages).
        const next = { ...body.previews };
        for (const [key, p] of Object.entries(previews)) {
          if ((noted.get(key) ?? 0) <= startedAt) continue;
          const got = next[key];
          if ((!got || newer(p, got)) && !isHidden(p.id)) next[key] = p;
        }
        previews = next;
        emit();
      }
    } catch {
      // offline: keep what we have
    } finally {
      inflight = null;
    }
  })();
  return inflight;
}

/** A message came in or went out: it is the newest of its conversation. */
export function notePreview(msg: Message): void {
  const key = stateKeyOf(msg);
  if (!key || isHidden(msg.id)) return;
  const prev = previews[key];
  if (prev && newer(prev, msg)) return;
  const text = msg.text.slice(0, PREVIEW_CHARS);
  if (prev && prev.id === msg.id && prev.text === text) return;
  noted.set(key, ++noteSeq);
  previews = {
    ...previews,
    [key]: {
      id: msg.id,
      type: msg.type,
      text,
      outgoing: msg.outgoing,
      sender_name: msg.sender_name ?? null,
      received_at: msg.received_at,
    },
  };
  emit();
}

subscribeDeleted(() => {
  if (!Object.values(previews).some((p) => isHidden(p.id))) return;
  window.clearTimeout(resyncTimer);
  resyncTimer = window.setTimeout(() => void syncPreviews(), 400);
});

/** Test helper. */
export function resetPreviewsForTest(next: Record<string, ChatPreview> = {}): void {
  previews = next;
  inflight = null;
  followUp = null;
  noted.clear();
  emit();
}
