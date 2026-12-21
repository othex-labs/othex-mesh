// Othex: close the hole a reconnect can leave in a conversation. The refresh after
// a reconnect (or a cache restore) loads the newest page; when more messages came
// in while away than one page holds, the loaded history and that page no longer
// touch. This pages forward from the last message we hold until it meets the new
// page, so nothing in between is missing. Messages that only arrived live after a
// disconnect are not proof the history before them is whole: `from` (the newest
// message held when the connection dropped) is where the trusted run ends.

import type { Message } from '../../types';

export interface Cursor {
  after: number;
  after_id: number;
}

export type FetchAfter = (cursor: Cursor) => Promise<Message[]>;

/** (received_at, id) order, oldest first. */
export function compareCursor(a: Message, b: Message): number {
  return a.received_at - b.received_at || a.id - b.id;
}

function cursorBefore(c: Cursor, m: Message): boolean {
  return c.after < m.received_at || (c.after === m.received_at && c.after_id < m.id);
}

/** Cursor just after a message. */
export function cursorOf(m: Message): Cursor {
  return { after: m.received_at, after_id: m.id };
}

/** The newest of `messages` as a cursor, or null. */
export function newestCursor(messages: readonly Message[]): Cursor | null {
  if (messages.length === 0) return null;
  return cursorOf(messages.reduce((a, b) => (compareCursor(b, a) > 0 ? b : a)));
}

export interface GapResult {
  /** Messages to merge in, oldest first: the gap pages plus the newest page. */
  fetched: Message[];
  /** True when the gap was too long: older loaded messages should be dropped. */
  dropOlder: boolean;
}

/**
 * Given what is loaded and the newest page just fetched, fetch whatever lies
 * between them. Returns the newest page unchanged when nothing is missing.
 */
export async function fillHistoryGap(
  current: readonly Message[],
  latest: readonly Message[],
  fetchAfter: FetchAfter,
  {
    pageSize,
    maxPages = 20,
    from = null,
  }: { pageSize: number; maxPages?: number; from?: Cursor | null }
): Promise<GapResult> {
  const result: GapResult = { fetched: [...latest], dropOlder: false };
  // A short newest page holds the whole conversation; nothing can be missing.
  if (latest.length < pageSize || latest.length === 0 || current.length === 0) return result;

  const oldestLatest = latest.reduce((a, b) => (compareCursor(b, a) < 0 ? b : a));
  const currentIds = new Set(current.map((m) => m.id));
  const trustedEndsEarlier = from !== null && cursorBefore(from, oldestLatest);
  // Overlap means the loaded run reaches into the new page: no gap (unless the
  // held run is only whole up to `from`).
  if (!trustedEndsEarlier && currentIds.has(oldestLatest.id)) return result;

  let newestHeld: Message | null = null;
  for (const m of current) {
    if (compareCursor(m, oldestLatest) >= 0) continue;
    if (!newestHeld || compareCursor(m, newestHeld) > 0) newestHeld = m;
  }
  let start: Cursor | null = newestHeld ? cursorOf(newestHeld) : null;
  if (trustedEndsEarlier && from && (!newestHeld || cursorBefore(from, newestHeld))) start = from;
  if (!start) return result;

  const gap: Message[] = [];
  let cursor: Cursor = start;
  for (let page = 0; page < maxPages; page++) {
    const data = await fetchAfter(cursor);
    let reached = false;
    for (const m of data) {
      if (compareCursor(m, oldestLatest) >= 0) {
        reached = true;
        break;
      }
      gap.push(m);
    }
    if (reached || data.length < pageSize) {
      result.fetched = mergeById(gap, latest);
      return result;
    }
    const last = data[data.length - 1];
    cursor = { after: last.received_at, after_id: last.id };
  }
  // Too far behind to fill: keep only the newest page and let "older" paging
  // walk back from it, so no hole is ever shown.
  result.dropOlder = true;
  return result;
}

/** Union by id, oldest first; the later list wins for the same id. */
export function mergeById(older: readonly Message[], newer: readonly Message[]): Message[] {
  const byId = new Map<number, Message>();
  for (const m of older) byId.set(m.id, m);
  for (const m of newer) {
    const prev = byId.get(m.id);
    byId.set(m.id, prev && prev.acked > m.acked ? { ...m, acked: prev.acked } : m);
  }
  return [...byId.values()].sort(compareCursor);
}
