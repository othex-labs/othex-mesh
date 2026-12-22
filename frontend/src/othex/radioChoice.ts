/**
 * Othex: shared state for multi-radio profiles.
 *
 * Holds the cached radio list (from /api/othex/radios) and the radio picked in the
 * send bar. api.ts asks othexRadioSendTarget() before every send; it stays out of
 * the way (returns null) while the profile has a single radio.
 *
 * The pick is kept on this device, so a refresh does not change which radio sends.
 * A device where nobody picked follows the default radio saved on the server.
 */

export const RADIOS_URL = './api/othex/radios';
const REFRESH_MS = 30_000;
/** A radio that is starting holds Send up, so its state is asked for again soon. */
const STARTING_MS = 3_000;
let soon: ReturnType<typeof setTimeout> | null = null;
/** A send may wait for the list: a request that hangs must not hold it up for good. */
const LIST_TIMEOUT_MS = 10_000;
const PICK_KEY = 'othex-send-radio';
const AUTO = 'auto';

/**
 * A radio's id means something in one installation only, and several can share a host
 * under sub-paths, so each keeps its own pick.
 */
function pickKey(): string {
  const path = new URL('.', window.location.href).pathname;
  return path === '/' ? PICK_KEY : `${PICK_KEY}:${path}`;
}

export interface OthexRadio {
  id: number;
  label: string;
  transport: 'tcp' | 'serial' | 'ble';
  address: string | null;
  port: number | null;
  pubkey: string | null;
  name: string | null;
  last_seen: number | null;
  enabled: boolean;
  is_primary: boolean;
  online: boolean;
  connecting: boolean;
  last_error: string | null;
  name_matches_profile: boolean | null;
  /** false while it is connected but still being read: it cannot send yet. */
  ready?: boolean;
  /** An extra radio that will take a message soon, also while its link is being replaced. */
  starting?: boolean;
  /** What it is busy with while it starts. The main radio is not online until it is done. */
  sync?: { stage: string; done: number | null; total: number | null } | null;
}

export interface OthexProfile {
  name: string | null;
  updated_at: number | null;
}

export interface OthexRadiosState {
  profile: OthexProfile;
  radios: OthexRadio[];
  read_only: boolean;
  note: string;
  /** The radio every device sends with until it picks one; null = best radio (auto). */
  default_radio_id?: number | null;
}

type Listener = () => void;

let state: OthexRadiosState | null = null;
/** This device's own pick: null = "Best radio (auto)", undefined = follow the default. */
let own: number | null | undefined = readPick();
let inflight: Promise<OthexRadiosState | null> | null = null;
let timer: number | null = null;
const listeners = new Set<Listener>();
/** Goes up when this tab saved a default: a list asked for before that is out of date. */
let defaultRev = 0;
/** Saves of the default run one after the other, so the last one asked for wins. */
let saving: Promise<unknown> = Promise.resolve();
const SAVE_TIMEOUT_MS = 15_000;
/** Goes up on every pick here, so a slow save of the default never undoes a newer pick. */
let pickRev = 0;

function readPick(): number | null | undefined {
  try {
    const saved = window.localStorage.getItem(pickKey());
    if (saved === AUTO) return null;
    const id = Number(saved);
    return saved && Number.isInteger(id) && id > 0 ? id : undefined;
  } catch {
    return undefined; // storage is off: the pick lasts until a refresh
  }
}

function savePick(pick: number | null | undefined): void {
  try {
    if (pick === undefined) window.localStorage.removeItem(pickKey());
    else window.localStorage.setItem(pickKey(), pick === null ? AUTO : String(pick));
  } catch {
    // storage is off or full: the pick still works until a refresh
  }
}

function emit(): void {
  for (const fn of listeners) fn();
}

export function getRadiosState(): OthexRadiosState | null {
  return state;
}

export function setRadiosState(next: OthexRadiosState): void {
  state = next;
  if (typeof own === 'number' && !next.radios.some((r) => r.id === own)) {
    // That radio was removed. Another tab may have picked one since: that pick stays.
    if (readPick() === own) savePick(undefined);
    own = undefined;
  }
  emit();
}

/** Connected, but the server still reads its settings and slots: it refuses a send. */
export function isStarting(r: OthexRadio): boolean {
  return r.ready === false && (r.online || !!r.sync || !!r.starting);
}

/** The main radio's link changed: read the list once more, after a request on its way. */
export async function refreshRadiosAfterChange(): Promise<void> {
  if (inflight) await inflight;
  await refreshRadios();
}

/** Fetch the list now (deduplicated while a request is running). */
export function refreshRadios(): Promise<OthexRadiosState | null> {
  if (inflight) return inflight;
  const stop = new AbortController();
  const timeout = setTimeout(() => stop.abort(), LIST_TIMEOUT_MS);
  inflight = (async () => {
    try {
      let rev: number;
      let data: OthexRadiosState;
      do {
        rev = defaultRev;
        const res = await fetch(RADIOS_URL, {
          headers: { Accept: 'application/json' },
          signal: stop.signal,
        });
        if (!res.ok) return state;
        data = (await res.json()) as OthexRadiosState;
      } while (rev !== defaultRev); // a default was saved meanwhile: ask again
      if (data && Array.isArray(data.radios)) setRadiosState(data);
    } catch {
      // Offline, server restarting or no answer in time: keep the last known list.
    } finally {
      clearTimeout(timeout);
      inflight = null;
      if (soon) clearTimeout(soon);
      soon =
        listeners.size > 0 && state?.radios.some(isStarting)
          ? setTimeout(() => void refreshRadios(), STARTING_MS)
          : null;
    }
    return state;
  })();
  return inflight;
}

export function subscribeRadios(fn: Listener): () => void {
  listeners.add(fn);
  if (listeners.size === 1) {
    if (state === null || state.radios.some(isStarting)) void refreshRadios();
    timer = window.setInterval(() => void refreshRadios(), REFRESH_MS);
  }
  return () => {
    listeners.delete(fn);
    if (listeners.size === 0 && timer !== null) {
      window.clearInterval(timer);
      timer = null;
      if (soon) clearTimeout(soon);
      soon = null;
    }
  };
}

/** The radio that sends: this device's pick, else the default. null = "Best radio (auto)". */
export function getChosenRadio(): number | null {
  if (own !== undefined) return own;
  const id = state?.default_radio_id ?? null;
  return id !== null && hasManyRadios() && state?.radios.some((r) => r.id === id) ? id : null;
}

/** Pick the sending radio on this device. `remember: false`: only until the next refresh. */
export function setChosenRadio(id: number | null, { remember = true } = {}): void {
  own = id;
  pickRev += 1;
  if (remember) savePick(id);
  emit();
}

/** Save the default radio for every device; this device then follows it too. */
export function saveDefaultRadio(id: number | null): Promise<void> {
  const before = { picks: pickRev, saved: readPick() };
  const run = saving.then(() => sendDefaultRadio(id, before));
  saving = run.catch(() => undefined);
  return run;
}

async function sendDefaultRadio(
  id: number | null,
  before: { picks: number; saved: number | null | undefined }
): Promise<void> {
  const stop = new AbortController();
  const timeout = setTimeout(() => stop.abort(), SAVE_TIMEOUT_MS);
  let res: Response;
  let refusal: { detail?: unknown } | null = null;
  try {
    res = await fetch(`${RADIOS_URL}/default`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
      body: JSON.stringify({ radio_id: id }),
      signal: stop.signal,
    });
    // The reason is read within the time limit too: the next save waits for this one.
    if (!res.ok) refusal = await res.json().catch(() => null);
  } catch {
    // It may have been saved all the same: ask the server what it holds.
    defaultRev += 1;
    void refreshRadios();
    throw new Error('No answer from the server. Check the default radio again.');
  } finally {
    clearTimeout(timeout);
  }
  if (!res.ok) {
    throw new Error(
      typeof refusal?.detail === 'string' ? refusal.detail : 'The default radio was not saved.'
    );
  }
  defaultRev += 1;
  if (pickRev === before.picks) {
    own = undefined;
    // Another tab may have picked one while this was being saved: that pick stays.
    if (readPick() === before.saved) savePick(undefined);
  }
  if (state) state = { ...state, default_radio_id: id };
  emit();
}

/** True when the profile has more than one radio (the multi-radio UI shows). */
export function hasManyRadios(s: OthexRadiosState | null = state): boolean {
  return (s?.radios.length ?? 0) > 1;
}

export function anyRadioOnline(s: OthexRadiosState | null = state): boolean {
  return s?.radios.some((r) => r.online) ?? false;
}

/**
 * Where api.ts should send. null: the plain core route (single radio, nothing
 * picked). Otherwise the Othex route, with radio_id null meaning "pick the best".
 * `followDefault`: nobody picked one here, so the server takes the default as it is saved
 * then. It may have been changed on another device since the list was read.
 */
export async function othexRadioSendTarget(): Promise<{
  radioId: number | null;
  followDefault?: true;
} | null> {
  // Right after opening the page the default radio is not known yet. Wait for the list
  // instead of sending with another radio than the one the user set.
  if (state === null && typeof own !== 'number' && (await refreshRadios()) === null) {
    throw new Error('The list of radios could not be loaded, so nothing was sent. Try again.');
  }
  const chosen = getChosenRadio();
  if (chosen === null && !hasManyRadios()) return null;
  return own === undefined ? { radioId: null, followDefault: true } : { radioId: chosen };
}

function utf8Length(text: string): number {
  return new TextEncoder().encode(text).length;
}

/**
 * The node name a channel message will carry ("Name: text"), for the composer's
 * byte budget. A picked radio uses its own name. "Best radio (auto)" uses the
 * longest name in the profile, so the text fits whichever radio sends it.
 * A single-radio profile keeps `fallback` (the main radio's name).
 */
export function composerSenderName(
  s: OthexRadiosState | null,
  picked: number | null,
  fallback: string | undefined
): string | undefined {
  if (picked === null && !hasManyRadios(s)) return fallback;
  const radios = s?.radios ?? [];
  // '' is a radio without a name, null one that has not said it yet (undefined: unknown)
  const row = radios.find((r) => r.id === picked);
  if (row) return row.name ?? (row.is_primary ? fallback : undefined);
  if (picked !== null) return fallback;
  // Auto: the longest name among the radios it can take now
  const on = radios.filter((r) => r.enabled);
  const online = on.filter((r) => r.online);
  const names = (online.length > 0 ? online : on)
    .map((r) => r.name ?? (r.is_primary ? fallback : null))
    .filter((n): n is string => n != null);
  if (names.length === 0) return fallback;
  return names.reduce((a, b) => (utf8Length(b) > utf8Length(a) ? b : a));
}

/** The shortest name a channel message may go out with: a text too long even with it fits
 * no radio. On Auto the server picks the radio, and refuses what is too long for that one. */
export function composerShortestName(
  s: OthexRadiosState | null,
  picked: number | null,
  fallback: string | undefined
): string | undefined {
  const shortest = (names: (string | null | undefined)[]) =>
    names
      .filter((n): n is string => n != null)
      .reduce<
        string | undefined
      >((a, b) => (a === undefined || utf8Length(b) < utf8Length(a) ? b : a), undefined);
  // The main radio's name is known from two places. After a rename on another device one of
  // them may be the old one for a moment.
  const nameOf = (r: OthexRadio) =>
    r.is_primary ? shortest([r.name, fallback]) : (r.name ?? undefined);
  const radios = s?.radios ?? [];
  if (picked !== null || !hasManyRadios(s)) {
    const row = radios.find((r) => (picked === null ? r.is_primary : r.id === picked));
    return row ? nameOf(row) : fallback;
  }
  // a radio that has not said its name yet may have none
  const names = radios.filter((r) => r.enabled).map((r) => nameOf(r) ?? '');
  return names.length > 0 ? shortest(names) : fallback;
}

/** Test helper: read this device's saved pick again, as a page load does. */
export function reloadRadioPick(): void {
  own = readPick();
}

/** Test helper. */
export function resetRadioChoice(): void {
  state = null;
  own = undefined;
  savePick(own);
  inflight = null;
  if (timer !== null) window.clearInterval(timer);
  timer = null;
  listeners.clear();
}
