// Othex: websocket events for the chat views. useWebSocket hands every unknown
// event here first (one line); listeners subscribe by event name.

export const READ_STATE_EVENT = 'othex_read_state';
export const CHANNEL_SLOTS_EVENT = 'othex_channel_slots';
/** A radio learned or lost a way to `public_key` (null: maybe to any contact). */
export const ROUTES_EVENT = 'othex_routes';

const KNOWN = new Set([READ_STATE_EVENT, CHANNEL_SLOTS_EVENT, ROUTES_EVENT]);

export interface ReadStateEvent {
  type: 'channel' | 'contact' | 'all';
  key: string | null;
  last_read_at: number;
}

type Handler = (data: unknown) => void;
const handlers = new Map<string, Set<Handler>>();

export function onOthexChatEvent(type: string, fn: Handler): () => void {
  let set = handlers.get(type);
  if (!set) handlers.set(type, (set = new Set()));
  set.add(fn);
  return () => set.delete(fn);
}

/** True when the event belongs to the chat views (handled or not). */
export function handleOthexChatEvent(type: string | undefined, data: unknown): boolean {
  if (!type || !KNOWN.has(type)) return false;
  for (const fn of handlers.get(type) ?? []) {
    try {
      fn(data);
    } catch (err) {
      console.error(`Othex ${type} handler failed:`, err);
    }
  }
  return true;
}

export function parseReadStateEvent(data: unknown): ReadStateEvent | null {
  if (!data || typeof data !== 'object') return null;
  const d = data as Record<string, unknown>;
  if (d.type !== 'channel' && d.type !== 'contact' && d.type !== 'all') return null;
  if (d.type !== 'all' && typeof d.key !== 'string') return null;
  const at = typeof d.last_read_at === 'number' ? d.last_read_at : Math.floor(Date.now() / 1000);
  return { type: d.type, key: typeof d.key === 'string' ? d.key : null, last_read_at: at };
}
