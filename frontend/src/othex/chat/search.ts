// Othex: message search helpers. Results grouped by day, the "In" and "From"
// filters, and the last search kept so leaving for a result and coming back
// lands on the same list and scroll spot.

import { useSyncExternalStore } from 'react';

import { dayLabel } from './messageMeta';

export interface SearchHit {
  id: number;
  type: 'PRIV' | 'CHAN';
  conversation_key: string;
  text: string;
  received_at: number;
  outgoing: boolean;
  sender_name: string | null;
}

/** "" = anywhere; "channel:KEY" or "contact:KEY" = one conversation. */
export type SearchIn = string;

/** Quote a name for a `user:` operator the way the server reads it. */
export function quoteOperatorValue(value: string): string {
  if (/^[^\s"\\]+$/.test(value)) return value;
  return `"${value.replace(/\\/g, '\\\\').replace(/"/g, '\\"')}"`;
}

/** The q sent to the server: the typed text plus the From filter. */
export function buildSearchQuery(text: string, from: string): string {
  const t = text.trim();
  if (!from) return t;
  const op = `user:${quoteOperatorValue(from)}`;
  return t ? `${t} ${op}` : op;
}

/** The In filter as API params. */
export function searchScope(scope: SearchIn): {
  type?: 'PRIV' | 'CHAN';
  conversation_key?: string;
} {
  const i = scope.indexOf(':');
  if (i < 0) return {};
  const kind = scope.slice(0, i);
  const key = scope.slice(i + 1);
  if (!key) return {};
  if (kind === 'channel') return { type: 'CHAN', conversation_key: key };
  if (kind === 'contact') return { type: 'PRIV', conversation_key: key };
  return {};
}

export interface DayGroup<T> {
  label: string;
  items: T[];
}

/** Newest-first hits into day groups, keeping their order. */
export function groupByDay<T extends { received_at: number }>(
  hits: readonly T[],
  now: Date = new Date()
): DayGroup<T>[] {
  const groups: DayGroup<T>[] = [];
  for (const hit of hits) {
    const label = dayLabel(hit.received_at, now);
    const last = groups[groups.length - 1];
    if (last && last.label === label) last.items.push(hit);
    else groups.push({ label, items: [hit] });
  }
  return groups;
}

/** The cursor for the next page: the oldest hit loaded so far. */
export function nextCursor(
  hits: readonly Pick<SearchHit, 'id' | 'received_at'>[]
): { before: number; before_id: number } | null {
  const last = hits[hits.length - 1];
  return last ? { before: last.received_at, before_id: last.id } : null;
}

/** Add a page, skipping anything already shown. */
export function mergePage<T extends { id: number }>(prev: readonly T[], page: readonly T[]): T[] {
  const seen = new Set(prev.map((h) => h.id));
  return [...prev, ...page.filter((h) => !seen.has(h.id))];
}

export interface SearchSnapshot {
  query: string;
  scope: SearchIn;
  from: string;
  results: SearchHit[];
  hasMore: boolean;
  scrollTop: number;
}

let snapshot: SearchSnapshot | null = null;

export function saveSearch(next: SearchSnapshot | null): void {
  snapshot = next;
}

export function lastSearch(): SearchSnapshot | null {
  return snapshot;
}

// The conversation a search result opened, so its header can offer the way back.
type Listener = () => void;
let returnKey: string | null = null;
const listeners = new Set<Listener>();

export function setSearchReturn(key: string | null): void {
  if (key === returnKey) return;
  returnKey = key;
  for (const fn of listeners) fn();
}

export function useSearchReturn(): string | null {
  return useSyncExternalStore(
    (fn) => {
      listeners.add(fn);
      return () => listeners.delete(fn);
    },
    () => returnKey,
    () => returnKey
  );
}

/** Test helper. */
export function resetSearchStateForTest(): void {
  snapshot = null;
  setSearchReturn(null);
}
