// Othex 1.2.0: a starred contact's day on the chat list ("12 packets today · heard
// by 3"). One GET /api/othex/watch serves every row: its `nodes` (the watch list)
// and its `chats` (starred chats not on the watch list). While a starred contact
// row is on screen it is asked again every few minutes (so the count moves on and
// starts over after midnight) and at once when a watch event arrives.

import { useEffect, useState } from 'react';

const WATCH_URL = './api/othex/watch';
/** Ask the server again after this long (ms). */
export const WATCH_REFRESH_MS = 5 * 60_000;

export interface WatchDay {
  packets_today: number;
  heard_by_today: number;
}

let byKey: Map<string, WatchDay> | null = null;
let fetchedAt = 0;
let inflight: Promise<void> | null = null;
let stale = false;
let timer: ReturnType<typeof setInterval> | null = null;
const listeners = new Set<() => void>();

function parse(data: unknown): Map<string, WatchDay> {
  const out = new Map<string, WatchDay>();
  const body = data as { nodes?: unknown; chats?: unknown } | null;
  const lists = [body?.nodes, body?.chats].filter(Array.isArray) as unknown[][];
  for (const n of lists.flat()) {
    const key = (n as { public_key?: unknown })?.public_key;
    const packets = (n as { packets_today?: unknown }).packets_today;
    const heard = (n as { heard_by_today?: unknown }).heard_by_today;
    if (typeof key !== 'string' || typeof packets !== 'number' || typeof heard !== 'number') {
      continue;
    }
    out.set(key.toLowerCase(), { packets_today: packets, heard_by_today: heard });
  }
  return out;
}

function load(force = false): void {
  if (inflight) {
    // Asked while a read is out: read again when it lands.
    if (force) stale = true;
    return;
  }
  if (!force && byKey && Date.now() - fetchedAt < WATCH_REFRESH_MS) return;
  stale = false;
  fetchedAt = Date.now();
  inflight = fetch(WATCH_URL, { headers: { Accept: 'application/json' } })
    .then(async (res) => {
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      byKey = parse(await res.json());
    })
    .catch(() => {
      // A failed read keeps the last good lines; with none yet, no line shows.
      // Asked again on the next refresh.
      byKey = byKey ?? new Map();
    })
    .finally(() => {
      inflight = null;
      listeners.forEach((fn) => fn());
      if (stale && listeners.size > 0) load(true);
    });
}

/** A favorite went quiet or is back (othex_node_watch): ask again if a row shows. */
export function invalidateWatchLine(): void {
  fetchedAt = 0;
  if (listeners.size > 0) load(true);
}

/** "12 packets today · heard by 3"; "No packets today" when quiet. */
export function watchLineText(day: WatchDay): string {
  if (day.packets_today <= 0) return 'No packets today';
  const packets = `${day.packets_today} packet${day.packets_today === 1 ? '' : 's'} today`;
  return day.heard_by_today > 0 ? `${packets} · heard by ${day.heard_by_today}` : packets;
}

/** The watch's day for a favorite contact, or null (not a favorite, not watched, not known yet). */
export function useWatchLine(publicKey: string | undefined, favorite: boolean): WatchDay | null {
  const [, setTick] = useState(0);
  const wanted = Boolean(publicKey) && favorite;
  useEffect(() => {
    if (!wanted) return;
    const fn = () => setTick((n) => n + 1);
    listeners.add(fn);
    load();
    // One timer for every mounted row, stopped when the last one goes.
    timer ??= setInterval(() => load(true), WATCH_REFRESH_MS);
    return () => {
      listeners.delete(fn);
      if (listeners.size === 0 && timer !== null) {
        clearInterval(timer);
        timer = null;
      }
    };
  }, [wanted]);
  if (!wanted || !publicKey || !byKey) return null;
  return byKey.get(publicKey.toLowerCase()) ?? null;
}

export function resetWatchLineForTests(): void {
  byKey = null;
  fetchedAt = 0;
  inflight = null;
  stale = false;
  if (timer !== null) clearInterval(timer);
  timer = null;
  listeners.clear();
}
