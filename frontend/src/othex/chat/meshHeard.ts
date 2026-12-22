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
  /** The analyzer's page for the packet; null while analyzer lookups are off (1.2.0). */
  url: string | null;
  /** Seconds until an open record is worth asking for again (server's clock); null when done. */
  ask_again_in?: number | null;
}

/** The server's answer for a batch; `rev` is the switch's revision (1.2.0). */
interface MeshHeardAnswer {
  enabled?: unknown;
  rev?: unknown;
  boot?: unknown;
  items?: MeshHeard[];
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
/**
 * 1.2.0: a switch event was heard on the socket that is open now. Only that is the
 * live word for analyzer links; a value from a chat answer, or from before the socket
 * went down, may be stale (the switch can change elsewhere meanwhile).
 */
let switchLive = false;
// Bumped by anything that makes an earlier read of the switch old: a change, a
// fresh word, the socket going down or coming back.
let switchEpoch = 0;
/** Records kept over a reconnect: shown again, they are asked for, even finished ones. */
const unconfirmed = new Set<number>();
/**
 * The socket is down: switch events are missed, so an answer is good only for the
 * moment it came (a record shown again is asked for again, each time, until it is back).
 */
let socketDown = true; // until the first open: records fetched before it are asked again
/** The socket has opened once (a first open reads again what was fetched before it). */
let everOpened = false;
/** Goes up each time the socket goes down: a request sent before is not live any more. */
let socketDowns = 0;
/** Something was read from the server before the socket first opened. */
let askedBeforeOpen = false;
/**
 * 1.2.0: the newest word on the switch by the server's revision (it goes up on every
 * change). Any answer older than it (a slow read, a PUT answered late) is dropped.
 */
let latest: { on: boolean | null; rev: number; boot: string | null } = {
  on: null,
  rev: -1,
  boot: null,
};
/** Goes up whenever `latest` changes: a request notes it when it goes out. */
let wordSeq = 0;
/** Runs of the server whose word is over: a later run has answered since. */
const pastBoots = new Set<string>();
/** The run heard on the open socket (an event, or an answer to a request sent while
 * it was open), and on which connection. */
let liveRun: { boot: string; conn: number } | null = null;

/** The run that is up now, as heard on the socket open now (null: not heard yet). */
function runningBoot(): string | null {
  if (liveRun === null || liveRun.conn !== connection || !everOpened || socketDown) return null;
  return liveRun.boot;
}

/** When a run began: the server starts each run's id with it (null: not said). */
function bootStart(boot: string): number | null {
  const m = /^(\d+)\./.exec(boot);
  return m ? Number(m[1]) : null;
}

/** Which run of the server gave the revision (null: not said, as by an older server). */
function bootOf(body: { boot?: unknown } | null | undefined): string | null {
  const boot = body?.boot;
  return typeof boot === 'string' && boot !== '' ? boot : null;
}

/** The revision an answer carries (null: none, as from an older server). */
function revOf(body: { rev?: unknown } | null | undefined): number | null {
  const rev = body?.rev;
  return typeof rev === 'number' && Number.isFinite(rev) ? rev : null;
}

/**
 * Is this word on the switch not older than the newest one? Keeps it when newer.
 * `asked`: `wordSeq` when the request went out (none for an event). `live`: it can
 * only come from the run of the server that is up now (an event on the open socket,
 * or an answer to a request sent while it was open).
 */
function freshWord(
  on: boolean,
  rev: number | null,
  asked?: number,
  boot: string | null = null,
  live = false
): boolean {
  if (rev === null) return true;
  const askedSince = asked === wordSeq;
  const event = asked === undefined;
  const running = runningBoot();
  if (boot !== null && (event || live)) {
    // From the run that is up now, whatever was heard before.
    pastBoots.delete(boot);
    liveRun = { boot, conn: connection };
    live = true;
  } else if (boot !== null && running !== null) {
    // The run that is up is known: another run's answer is from one that is over.
    if (boot !== running) return false;
    live = true;
  } else if (boot !== null && pastBoots.has(boot)) {
    // A run a later one has answered for since (a PUT answered late by it).
    return false;
  }
  if (boot !== null && latest.boot !== null && boot !== latest.boot) {
    // Another run of the server (restarted, perhaps on a database restored from a
    // backup): its revisions do not compare with the old run's. The run that is up
    // now has the word (its event, or an answer to a request sent while the socket
    // was open to it); otherwise a later run's word is newer, and an earlier run's
    // counts only when asked after the newest word (the clock went back over a
    // restart). The other run is over then.
    const mine = bootStart(boot);
    const theirs = bootStart(latest.boot);
    const later = mine !== null && theirs !== null && mine > theirs;
    if (!live && !later && !askedSince) return false;
    pastBoots.add(latest.boot);
  } else {
    // Asked after the newest word came, and still older: the server went back (its
    // database replaced). Its word is the newest now, or the asks never end.
    if (rev < latest.rev && !askedSince) return false;
    // The same revision both ways is only the moment a switch-off takes effect before
    // it is stored: an "on" with it from a request older than the "off" is from before.
    if (rev === latest.rev && latest.on === false && on && !askedSince) return false;
  }
  if (rev !== latest.rev || on !== latest.on || boot !== latest.boot) wordSeq += 1;
  latest = { on, rev, boot };
  return true;
}
const switchListeners = new Set<(on: boolean) => void>();
// Told every fresh word on the switch (an event, or a server read after a reconnect),
// changed or not: a link that read the switch while the socket was down needs it.
const switchWordListeners = new Set<(on: boolean) => void>();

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
    const epoch = switchEpoch;
    const asked = wordSeq;
    if (!everOpened) askedBeforeOpen = true;
    const live = openNow();
    let body: MeshHeardAnswer | null = null;
    try {
      const res = await fetch(`${URL_BASE}?ids=${part.join(',')}`, {
        headers: { Accept: 'application/json' },
      });
      if (res.ok) body = (await res.json()) as MeshHeardAnswer;
    } catch {
      body = null;
    }
    // The switch changed while this was out: its answer may be from before, and
    // every shown message was asked again already.
    if (gen !== generation) continue;
    // Likewise for a reconnect: what was shown then was asked again already.
    if (conn !== connection) continue;
    if (body === null) {
      failed(part); // with the growing wait, even when a newer word came meanwhile
      continue;
    }
    // A newer word on the switch came meanwhile (even one that changed nothing, or
    // the socket going down), or the answer is older than one already heard (by the
    // server's revision): it may carry the switch from before. Ask again for what is
    // still shown.
    const fresh =
      typeof body.enabled !== 'boolean' ||
      freshWord(body.enabled, revOf(body), asked, bootOf(body), live());
    if (epoch !== switchEpoch || !fresh) {
      for (const id of part) if (waiters.has(id)) ask(id);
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
      // While the socket is down the switch may change unheard: shown again, ask again
      // (a record first fetched in the outage too).
      if (socketDown) unconfirmed.add(id);
      else unconfirmed.delete(id);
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
    unconfirmed.delete(id);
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
  switchLive = false;
  socketDown = false;
  switchEpoch += 1;
  for (const id of Array.from(cache.keys())) {
    if (waiters.has(id)) continue;
    cache.delete(id);
    unconfirmed.delete(id);
  }
  for (const id of waiters.keys()) {
    if (cache.has(id)) unconfirmed.add(id);
    ask(id);
  }
  checkSwitch(0);
}

const switchCared = () =>
  waiters.size > 0 || switchListeners.size > 0 || switchWordListeners.size > 0;

function switchWord(): void {
  switchEpoch += 1;
  const on = switchOn;
  if (on !== null) switchWordListeners.forEach((fn) => fn(on));
}

function checkSwitch(attempt: number): void {
  if (switchCheckTimer !== null) clearTimeout(switchCheckTimer);
  switchCheckTimer = null;
  const gen = generation;
  const conn = connection;
  const epoch = switchEpoch;
  // A read from before a later reconnect, switch change or fresh word (an event, even
  // one that changed nothing) is not the latest word.
  const current = () => gen === generation && conn === connection && epoch === switchEpoch;
  readAnalyzerLookups()
    .then(({ on, newest }) => {
      // Not known yet (only events so far) counts as changed: start from the server.
      // A read the revisions call the newest word counts even when something came
      // meanwhile (a PUT answered late by a run since restarted, say).
      if (!newest && !current()) return;
      if (on !== switchOn) switchChanged(on);
      switchWord();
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
  return (await readAnalyzerLookups()).on;
}

/** Read the switch; `newest`: its revision says it is the newest word (not just not older). */
export async function readAnalyzerLookups(): Promise<{ on: boolean; newest: boolean }> {
  const asked = wordSeq;
  if (!everOpened) askedBeforeOpen = true;
  const live = openNow();
  const res = await fetch(SWITCH_URL, { headers: { Accept: 'application/json' } });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  const body = (await res.json()) as { enabled?: unknown; rev?: unknown; boot?: unknown };
  const on = Boolean(body.enabled);
  const rev = revOf(body);
  // Older than a word already heard: that one is the answer.
  if (!freshWord(on, rev, asked, bootOf(body), live())) {
    return { on: latest.on ?? on, newest: false };
  }
  // The newest word by its revision: everything follows it, whoever asked (Settings'
  // own read after an older one answered first, say). Not known yet and on: records
  // from events are fine as they are.
  if (rev !== null && on !== switchOn && !(switchOn === null && on)) switchChanged(on);
  return { on, newest: rev !== null };
}

/** Sent while the socket is open: still open, never down since, when answered. */
function openNow(): () => boolean {
  const conn = connection;
  const downs = socketDowns;
  const open = everOpened && !socketDown;
  return () => open && conn === connection && downs === socketDowns && !socketDown;
}

export async function setAnalyzerLookups(enabled: boolean): Promise<boolean> {
  const asked = wordSeq;
  if (!everOpened) askedBeforeOpen = true;
  const live = openNow();
  const heard = switchHeard;
  const gen = generation;
  const res = await fetch(SWITCH_URL, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    body: JSON.stringify({ enabled }),
  });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  const body = (await res.json()) as { enabled?: unknown; rev?: unknown; boot?: unknown };
  const on = Boolean(body.enabled);
  const rev = revOf(body);
  const before = latest;
  // An answer older than a word already heard (a change made elsewhere after this
  // one, read after a reconnect while this answer was on the way) is not the switch.
  if (!freshWord(on, rev, asked, bootOf(body), live())) return latest.on ?? on;
  if (rev !== null) {
    // The revision says it is the newest word, even after a reconnect read from
    // before it; already applied (its own event came first): nothing to redo.
    if (rev === before.rev && bootOf(body) === before.boot && switchOn === on) return on;
  } else if ((switchHeard !== heard || gen !== generation) && switchOn !== null) {
    // An older server (no revisions): a switch event heard meanwhile (ours or another
    // page's), or a change learned from a record answer, is the newer word.
    return switchOn;
  }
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
  switchEpoch += 1;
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

/** The switch as last heard from the server, listened for or not (null: not yet). */
export function analyzerSwitchHeard(): boolean | null {
  return switchOn;
}

/**
 * The switch as heard over the socket that is open now, or null when no event came on
 * it (links then read the server, and unknown counts as off).
 */
export function analyzerSwitchLive(): boolean | null {
  return switchLive ? switchOn : null;
}

/** The socket is open (the first time too): switch events are heard again. */
export function noteMeshHeardSocketOpen(): void {
  const first = !everOpened;
  everOpened = true;
  socketDown = false;
  // The first open: anything read before it (a record, the switch for Settings or a
  // link, an answer still on the way) may predate a switch change it never heard (the
  // server sends no switch state on connect). Read again, as after a reconnect (an
  // answer still on the way is dropped; reconnects do that themselves).
  if (first && (askedBeforeOpen || cache.size > 0 || switchOn !== null)) refreshMeshHeard();
}

/**
 * The socket went down: switch events may be missed until it is back. Kept records
 * are asked for again when shown next, and the switch is read from the server
 * (it may change elsewhere meanwhile; links from cached records follow that read).
 */
export function markAnalyzerSwitchStale(): void {
  switchLive = false;
  socketDown = true;
  socketDowns += 1;
  switchEpoch += 1;
  // Every kept record, shown now or not: one in a chat opened again while the socket
  // is down must not show its link without asking.
  for (const id of cache.keys()) unconfirmed.add(id);
  if (switchCared()) checkSwitch(0);
}

/**
 * A read of the switch made elsewhere (a link, Settings) at `epoch`: when nothing
 * newer came since and it differs from what is known, it is the latest word.
 */
export function noteAnalyzerSwitchRead(on: boolean, epoch: number): void {
  if (epoch !== switchEpoch || on === switchOn) return;
  // Not known yet and on: records from events are fine as they are.
  if (switchOn === null && on) return;
  switchChanged(on);
}

/** Changes whenever an earlier read of the switch has become old. */
export function analyzerSwitchEpoch(): number {
  return switchEpoch;
}

/** Follow the switch (Settings shows it); returns the unsubscribe. */
export function onAnalyzerSwitch(fn: (on: boolean) => void): () => void {
  switchListeners.add(fn);
  return () => {
    switchListeners.delete(fn);
  };
}

/** Hear every fresh word on the switch, changed or not; returns the unsubscribe. */
export function onAnalyzerSwitchWord(fn: (on: boolean) => void): () => void {
  switchWordListeners.add(fn);
  return () => {
    switchWordListeners.delete(fn);
  };
}

/** The server says the switch changed ("othex_analyzer_lookups"). */
export function applyAnalyzerSwitchEvent(data: unknown): void {
  const enabled = (data as { enabled?: unknown } | null)?.enabled;
  if (typeof enabled !== 'boolean') return;
  // Older than a word already heard (a read made after a later change): not the switch.
  const word = data as { rev?: unknown; boot?: unknown };
  if (!freshWord(enabled, revOf(word), undefined, bootOf(word))) return;
  switchHeard += 1;
  switchLive = true;
  if (enabled !== switchOn) switchChanged(enabled);
  switchWord();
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
  switchLive = false;
  switchEpoch = 0;
  socketDown = true;
  everOpened = false;
  socketDowns = 0;
  askedBeforeOpen = false;
  latest = { on: null, rev: -1, boot: null };
  wordSeq = 0;
  pastBoots.clear();
  liveRun = null;
  unconfirmed.clear();
  switchListeners.clear();
  switchWordListeners.clear();
  retryPlanned.clear();
  if (switchCheckTimer !== null) clearTimeout(switchCheckTimer);
  switchCheckTimer = null;
}
