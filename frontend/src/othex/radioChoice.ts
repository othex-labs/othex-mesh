/**
 * Othex: shared state for multi-radio profiles.
 *
 * Holds the cached radio list (from /api/othex/radios) and the radio picked in the
 * send bar. api.ts asks othexRadioSendTarget() before every send; it stays out of
 * the way (returns null) while the profile has a single radio.
 */

export const RADIOS_URL = './api/othex/radios';
const REFRESH_MS = 30_000;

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
}

type Listener = () => void;

let state: OthexRadiosState | null = null;
/** null = "Best radio (auto)". */
let chosen: number | null = null;
let inflight: Promise<OthexRadiosState | null> | null = null;
let timer: number | null = null;
const listeners = new Set<Listener>();

function emit(): void {
  for (const fn of listeners) fn();
}

export function getRadiosState(): OthexRadiosState | null {
  return state;
}

export function setRadiosState(next: OthexRadiosState): void {
  state = next;
  if (chosen !== null && !next.radios.some((r) => r.id === chosen)) chosen = null;
  emit();
}

/** Fetch the list now (deduplicated while a request is running). */
export function refreshRadios(): Promise<OthexRadiosState | null> {
  if (inflight) return inflight;
  inflight = (async () => {
    try {
      const res = await fetch(RADIOS_URL, { headers: { Accept: 'application/json' } });
      if (!res.ok) return state;
      const data = (await res.json()) as OthexRadiosState;
      if (data && Array.isArray(data.radios)) setRadiosState(data);
    } catch {
      // Offline or server restarting: keep the last known list.
    } finally {
      inflight = null;
    }
    return state;
  })();
  return inflight;
}

export function subscribeRadios(fn: Listener): () => void {
  listeners.add(fn);
  if (listeners.size === 1) {
    if (state === null) void refreshRadios();
    timer = window.setInterval(() => void refreshRadios(), REFRESH_MS);
  }
  return () => {
    listeners.delete(fn);
    if (listeners.size === 0 && timer !== null) {
      window.clearInterval(timer);
      timer = null;
    }
  };
}

export function getChosenRadio(): number | null {
  return chosen;
}

export function setChosenRadio(id: number | null): void {
  chosen = id;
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
 * Where api.ts should send. null: the plain upstream route (single radio, nothing
 * picked). Otherwise the Othex route, with radio_id null meaning "pick the best".
 */
export function othexRadioSendTarget(): { radioId: number | null } | null {
  if (chosen === null && !hasManyRadios()) return null;
  return { radioId: chosen };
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
  if (picked !== null) return radios.find((r) => r.id === picked)?.name ?? fallback;
  const names = radios.map((r) => r.name).filter((n): n is string => !!n);
  if (fallback) names.push(fallback);
  if (names.length === 0) return fallback;
  return names.reduce((a, b) => (utf8Length(b) > utf8Length(a) ? b : a));
}

/** Test helper. */
export function resetRadioChoice(): void {
  state = null;
  chosen = null;
  inflight = null;
  if (timer !== null) window.clearInterval(timer);
  timer = null;
  listeners.clear();
}
