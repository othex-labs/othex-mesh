// Othex 1.1.7: how the wider mesh heard our own channel sends ("mesh 33").
// The server asks the public mesh analyzer about 10 s and 60 s after each send
// (only with the "analyzer lookups" switch on) and pushes "othex_mesh_heard"
// events; this keeps the answers per message, batched like the heard-by rows.

import { useEffect, useState } from 'react';

/** The server's record for one send. `observers` is null while unknown. */
export interface MeshHeard {
  message_id: number;
  hash: string;
  sent_at: number;
  checks: number;
  observers: number | null;
  done: boolean;
  url: string;
  /** Seconds until an open record is worth asking for again (server's clock); null when done. */
  ask_again_in?: number | null;
}

/** undefined: not known yet; null: no lookups for this message (switch off). */
export type MeshHeardState = MeshHeard | null | undefined;

const URL_BASE = './api/othex/mesh-heard';
const SWITCH_URL = './api/othex/analyzer/lookups';
const BATCH_MS = 40;
const MAX_IDS = 200;
const MAX_CACHED = 600;
/** Waits before asking again after a failed fetch; then give up (no chip). */
const RETRY_MS = [2_000, 6_000, 18_000];
/** After the last retry: ask again this much later while the message is shown. */
const GAVE_UP_RETRY_MS = 60_000;
/** An open record without the server's hint is asked for again after this. */
const ASK_AGAIN_FALLBACK_S = 30;

const cache = new Map<number, MeshHeard | null>();
const wanted = new Set<number>();
const waiters = new Map<number, Set<() => void>>();
const refetchTimers = new Map<number, ReturnType<typeof setTimeout>>();
const retryTimers = new Set<ReturnType<typeof setTimeout>>();
const failures = new Map<number, number>(); // message id -> failed fetches in a row
const gaveUp = new Set<number>(); // stored null after the last retry; asked again later
let flushTimer: ReturnType<typeof setTimeout> | null = null;
/** The server's switch as last heard (null: not yet); events are ignored while off. */
let switchOn: boolean | null = null;
/** Goes up on every switch change: an answer to a request sent before it is dropped. */
let generation = 0;
/** Goes up on every switch event, changed or not: the server's latest word. */
let switchHeard = 0;
/** Goes up on every reconnect: an answer to a request sent before it is dropped. */
let connection = 0;
/** Records kept over a reconnect: shown again, they are asked for, even finished ones. */
const unconfirmed = new Set<number>();
const switchListeners = new Set<(on: boolean) => void>();

function notify(id: number): void {
  waiters.get(id)?.forEach((fn) => fn());
}

function store(id: number, item: MeshHeard | null): void {
  cache.delete(id); // newest last, for the trim
  cache.set(id, item);
  planRefetch(id, item);
  notify(id);
}

/**
 * A record still open: ask again when the server says (a missed event). The
 * delay comes from the server, so a browser clock that is off does not matter.
 */
function planRefetch(id: number, item: MeshHeard | null): void {
  const old = refetchTimers.get(id);
  if (old !== undefined) clearTimeout(old);
  refetchTimers.delete(id);
  if (!item || item.done) return;
  const hint = item.ask_again_in;
  const wait = typeof hint === 'number' && hint >= 0 ? hint : ASK_AGAIN_FALLBACK_S;
  refetchTimers.set(
    id,
    setTimeout(
      () => {
        refetchTimers.delete(id);
        if (waiters.has(id)) ask(id);
      },
      Math.max(1, wait) * 1000
    )
  );
}

/** Reading the switch after a reconnect failed: try again (5 s, 15 s, then each minute). */
const SWITCH_RETRY_MS = [5_000, 15_000, 60_000];
let switchCheckTimer: ReturnType<typeof setTimeout> | null = null;
/** Ids with a retry already planned: a second failure does not start a second chain. */
const retryPlanned = new Set<number>();

function ask(id: number): void {
  wanted.add(id);
  if (flushTimer === null) flushTimer = setTimeout(() => void flush(), BATCH_MS);
}

/** The fetch failed: try again with a growing wait; after the last, stop loading. */
function failed(ids: number[]): void {
  const byWait = new Map<number, number[]>();
  for (const id of ids) {
    if (retryPlanned.has(id)) continue;
    // The retries below take over: an open record's ask-again timer would add asks.
    const planned = refetchTimers.get(id);
    if (planned !== undefined) clearTimeout(planned);
    refetchTimers.delete(id);
    if (gaveUp.has(id)) {
      // Already past the quick retries: only the once-a-minute ask from here on.
      byWait.set(GAVE_UP_RETRY_MS, [...(byWait.get(GAVE_UP_RETRY_MS) ?? []), id]);
      continue;
    }
    const n = (failures.get(id) ?? 0) + 1;
    if (n > RETRY_MS.length) {
      // No chip rather than loading forever; an open record stays (Resend hidden)
      // until a later ask settles it, so keep asking, slowly, while it is shown.
      failures.delete(id);
      gaveUp.add(id);
      if (cache.get(id) === undefined) store(id, null);
      byWait.set(GAVE_UP_RETRY_MS, [...(byWait.get(GAVE_UP_RETRY_MS) ?? []), id]);
      continue;
    }
    failures.set(id, n);
    const wait = RETRY_MS[n - 1];
    byWait.set(wait, [...(byWait.get(wait) ?? []), id]);
  }
  byWait.forEach((again, wait) => {
    again.forEach((id) => retryPlanned.add(id));
    const t = setTimeout(() => {
      retryTimers.delete(t);
      for (const id of again) {
        retryPlanned.delete(id);
        if (waiters.has(id) && needsAsking(id)) ask(id);
      }
    }, wait);
    retryTimers.add(t);
  });
}

async function flush(): Promise<void> {
  flushTimer = null;
  const ids = Array.from(wanted);
  wanted.clear();
  for (let i = 0; i < ids.length; i += MAX_IDS) {
    const part = ids.slice(i, i + MAX_IDS);
    const gen = generation;
    const conn = connection;
    let body: { enabled?: unknown; items?: MeshHeard[] } | null = null;
    try {
      const res = await fetch(`${URL_BASE}?ids=${part.join(',')}`, {
        headers: { Accept: 'application/json' },
      });
      if (res.ok) body = (await res.json()) as { enabled?: unknown; items?: MeshHeard[] };
    } catch {
      body = null;
    }
    // The switch changed while this was out: its answer may be from before, and
    // every shown message was asked again already.
    if (gen !== generation) continue;
    // Likewise for a reconnect: what was shown then was asked again already.
    if (conn !== connection) continue;
    if (body === null) {
      failed(part);
      continue;
    }
    if (typeof body.enabled === 'boolean' && body.enabled !== switchOn) {
      // Changed elsewhere and the event was missed, or off while records came
      // only from live events: start over from the server.
      const fromEvents =
        switchOn === null &&
        !body.enabled &&
        Array.from(cache.entries()).some(([id, item]) => item && !part.includes(id));
      if (switchOn !== null || fromEvents) {
        switchChanged(body.enabled);
        continue;
      }
    }
    for (const id of part) {
      failures.delete(id);
      gaveUp.delete(id);
      unconfirmed.delete(id);
    }
    if (typeof body.enabled === 'boolean') switchOn = body.enabled;
    // Lookups off: no chip for anything, even records kept from before.
    const items = body.enabled === false ? [] : (body.items ?? []);
    const byId = new Map(items.map((it) => [it.message_id, it]));
    for (const id of part) store(id, byId.get(id) ?? null);
  }
  trim();
}

/** Worth asking the server again: unknown, still open, given up, or kept over a reconnect. */
function needsAsking(id: number): boolean {
  const item = cache.get(id);
  return (
    item === undefined || gaveUp.has(id) || unconfirmed.has(id) || (item !== null && !item.done)
  );
}

function trim(): void {
  if (cache.size <= MAX_CACHED) return;
  for (const id of cache.keys()) {
    if (cache.size <= MAX_CACHED) break;
    if (waiters.has(id) || wanted.has(id)) continue;
    cache.delete(id);
  }
}

/**
 * The socket came back: events may have been missed, so ask again for every
 * shown message whose record is open, unknown or failed.
 */
export function refreshMeshHeard(): void {
  // Events and switch changes may have been missed while the connection was
  // down: drop answers still on the way, forget records not shown now, ask
  // again for every shown one (each answer carries the switch; until one comes,
  // a record shown again is asked for, finished or not), and read the switch
  // for Settings.
  connection += 1;
  for (const id of Array.from(cache.keys())) if (!waiters.has(id)) cache.delete(id);
  for (const id of waiters.keys()) {
    if (cache.has(id)) unconfirmed.add(id);
    ask(id);
  }
  checkSwitch(0);
}

const switchCared = () => waiters.size > 0 || switchListeners.size > 0;

function checkSwitch(attempt: number): void {
  if (switchCheckTimer !== null) clearTimeout(switchCheckTimer);
  switchCheckTimer = null;
  const gen = generation;
  const conn = connection;
  // A read from before a later reconnect (or switch change) is not the latest word.
  const current = () => gen === generation && conn === connection;
  getAnalyzerLookups()
    .then((on) => {
      // Not known yet (only events so far) counts as changed: start from the server.
      if (current() && on !== switchOn) switchChanged(on);
    })
    .catch(() => {
      if (!current() || !switchCared()) return;
      const wait = SWITCH_RETRY_MS[Math.min(attempt, SWITCH_RETRY_MS.length - 1)];
      switchCheckTimer = setTimeout(() => {
        switchCheckTimer = null;
        if (current() && switchCared()) checkSwitch(attempt + 1);
      }, wait);
    });
}

/** The cached record for a message, without asking the server. */
export function peekMeshHeard(messageId: number): MeshHeardState {
  return cache.get(messageId);
}

/** The server pushed a record ("othex_mesh_heard"). */
export function applyMeshHeardEvent(data: unknown): void {
  if (switchOn === false) return; // sent before the switch went off
  const item = data as Partial<MeshHeard> | null;
  const id = Number(item?.message_id);
  if (!item || !Number.isFinite(id) || typeof item.hash !== 'string') return;
  unconfirmed.delete(id); // the server's newest word
  store(id, item as MeshHeard);
}

/** The record for one of our channel sends; `enabled` false skips the fetch. */
export function useMeshHeard(messageId: number, enabled = true): MeshHeardState {
  const [, bump] = useState(0);
  useEffect(() => {
    if (!enabled) return;
    const fn = () => bump((n) => n + 1);
    let set = waiters.get(messageId);
    if (!set) waiters.set(messageId, (set = new Set()));
    set.add(fn);
    // Shown again (a conversation opened): ask unless the record is final.
    if (needsAsking(messageId)) ask(messageId);
    return () => {
      set.delete(fn);
      if (set.size === 0) waiters.delete(messageId);
    };
  }, [messageId, enabled]);
  return enabled ? cache.get(messageId) : undefined;
}

/** The "analyzer lookups" switch (server-wide, ships off). */
export async function getAnalyzerLookups(): Promise<boolean> {
  const res = await fetch(SWITCH_URL, { headers: { Accept: 'application/json' } });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return Boolean(((await res.json()) as { enabled?: unknown }).enabled);
}

export async function setAnalyzerLookups(enabled: boolean): Promise<boolean> {
  const heard = switchHeard;
  const gen = generation;
  const res = await fetch(SWITCH_URL, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    body: JSON.stringify({ enabled }),
  });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  const on = Boolean(((await res.json()) as { enabled?: unknown }).enabled);
  // A switch event heard meanwhile (ours or another page's), or a change learned
  // from a record answer, is the newer word.
  if ((switchHeard !== heard || gen !== generation) && switchOn !== null) return switchOn;
  switchChanged(on);
  return on;
}

/**
 * The switch changed (here or on another page): forget every cached record, so
 * nothing kept from before decides a chip or Resend, and ask again for every
 * shown message. Until the answer comes, Resend waits ("loading").
 */
function switchChanged(on: boolean): void {
  switchOn = on;
  generation += 1;
  cache.clear();
  refetchTimers.forEach((t) => clearTimeout(t));
  refetchTimers.clear();
  retryTimers.forEach((t) => clearTimeout(t));
  retryTimers.clear();
  retryPlanned.clear();
  if (switchCheckTimer !== null) clearTimeout(switchCheckTimer);
  switchCheckTimer = null;
  failures.clear();
  gaveUp.clear();
  unconfirmed.clear();
  for (const id of waiters.keys()) {
    notify(id);
    ask(id);
  }
  switchListeners.forEach((fn) => fn(on));
}

/** Follow the switch (Settings shows it); returns the unsubscribe. */
export function onAnalyzerSwitch(fn: (on: boolean) => void): () => void {
  switchListeners.add(fn);
  return () => {
    switchListeners.delete(fn);
  };
}

/** The server says the switch changed ("othex_analyzer_lookups"). */
export function applyAnalyzerSwitchEvent(data: unknown): void {
  const enabled = (data as { enabled?: unknown } | null)?.enabled;
  if (typeof enabled !== 'boolean') return;
  switchHeard += 1;
  if (enabled !== switchOn) switchChanged(enabled);
}

/** Tests only. */
export function resetMeshHeardForTests(): void {
  cache.clear();
  wanted.clear();
  waiters.clear();
  refetchTimers.forEach((t) => clearTimeout(t));
  refetchTimers.clear();
  retryTimers.forEach((t) => clearTimeout(t));
  retryTimers.clear();
  failures.clear();
  gaveUp.clear();
  if (flushTimer !== null) clearTimeout(flushTimer);
  flushTimer = null;
  switchOn = null;
  generation = 0;
  switchHeard = 0;
  connection = 0;
  unconfirmed.clear();
  switchListeners.clear();
  retryPlanned.clear();
  if (switchCheckTimer !== null) clearTimeout(switchCheckTimer);
  switchCheckTimer = null;
}
