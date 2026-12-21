/**
 * Othex: one place that says what the app can do right now.
 *
 * - server reachable: the live socket is open and has answered recently
 *   (pings that go unanswered mark it stale)
 * - radio connected: from the server's health events
 * - read_only / protected / queue_held: from GET /api/othex/status
 *
 * The server still enforces every rule; this only drives what the UI shows.
 */
import { useEffect, useState, useSyncExternalStore } from 'react';

export type SocketState = 'connecting' | 'open' | 'closed';

export interface Capabilities {
  /** The live link to the server is open and answering. */
  serverReachable: boolean;
  /** The socket is open but stopped answering pings. */
  stale: boolean;
  /** The radio bridge reports a connected radio (null until the first health event). */
  radioConnected: boolean | null;
  /** The server has the radio in listen-only mode. */
  readOnly: boolean;
  /** Protected-radio mode: settings that write to the radio are locked. */
  protected: boolean;
  /** Why queued messages are still on the radio, or null. */
  queueHeld: string | null;
  /** Last time anything arrived from the server (ms since epoch, 0 = never). */
  lastSeen: number;
  /** Last time a radio packet arrived (ms since epoch, 0 = none yet). */
  lastPacket: number;
  /** The status endpoint has answered at least once. */
  statusLoaded: boolean;
}

interface InternalState {
  socket: SocketState;
  stale: boolean;
  radioConnected: boolean | null;
  readOnly: boolean;
  protected: boolean;
  queueHeld: string | null;
  lastSeen: number;
  lastPacket: number;
  statusLoaded: boolean;
}

export const STATUS_URL = './api/othex/status';
export const STATUS_REFRESH_MS = 60_000;
/** No traffic for this long while open (pings go every 30 s) = stale. */
export const STALE_AFTER_MS = 75_000;
/** A wake-up ping that gets no answer within this long = stale. */
export const PROBE_TIMEOUT_MS = 8_000;

const initial = (): InternalState => ({
  socket: 'connecting',
  stale: false,
  radioConnected: null,
  readOnly: false,
  protected: false,
  queueHeld: null,
  lastSeen: 0,
  lastPacket: 0,
  statusLoaded: false,
});

let state: InternalState = initial();
let snapshot: Capabilities = toCapabilities(state);
const listeners = new Set<() => void>();

function toCapabilities(s: InternalState): Capabilities {
  return {
    serverReachable: s.socket === 'open' && !s.stale,
    stale: s.stale,
    radioConnected: s.radioConnected,
    readOnly: s.readOnly,
    protected: s.protected,
    queueHeld: s.queueHeld,
    lastSeen: s.lastSeen,
    lastPacket: s.lastPacket,
    statusLoaded: s.statusLoaded,
  };
}

function set(patch: Partial<InternalState>) {
  let changed = false;
  for (const key of Object.keys(patch) as (keyof InternalState)[]) {
    if (state[key] !== patch[key]) {
      changed = true;
      break;
    }
  }
  if (!changed) return;
  state = { ...state, ...patch };
  snapshot = toCapabilities(state);
  listeners.forEach((fn) => fn());
}

// ── Last connection, for the offline screen (public/sw.js reads it) ─────────

export const LAST_ONLINE_KEY = 'othex-last-online';
let lastOnlineWrite = 0;

function rememberOnline(now: number) {
  if (now - lastOnlineWrite < 30_000) return;
  lastOnlineWrite = now;
  try {
    localStorage.setItem(LAST_ONLINE_KEY, String(now));
  } catch {
    // storage may be unavailable
  }
}

// ── Fed by the socket hook ────────────────────────────────────────────────

export function noteSocketConnecting() {
  set({ socket: state.socket === 'open' ? 'open' : 'connecting' });
}

export function noteSocketOpen() {
  const now = Date.now();
  set({ socket: 'open', stale: false, lastSeen: now });
  rememberOnline(now);
  void refreshStatus(); // a reconnect may come with a changed server state
}

export function noteSocketClosed() {
  set({ socket: 'closed', stale: false });
}

/** Anything arrived from the server: a message, a health event or a pong. */
export function noteSocketActivity(now = Date.now()) {
  // Only touch lastSeen when it moves by a second, to avoid re-rendering per packet.
  if (state.stale || now - state.lastSeen >= 1000) set({ stale: false, lastSeen: now });
  if (state.socket === 'open') rememberOnline(now);
}

export function noteSocketStale() {
  if (state.socket === 'open') set({ stale: true });
}

export function noteRadioConnected(connected: boolean) {
  const was = state.radioConnected;
  set({ radioConnected: connected });
  // queue_held clears on the server when the radio connects again
  if (was !== null && was !== connected) void refreshStatus();
}

export function notePacket(now = Date.now()) {
  if (now - state.lastPacket >= 1000) set({ lastPacket: now });
}

/** True when an open socket has gone quiet for too long. */
export function isOverdue(now = Date.now()): boolean {
  return state.socket === 'open' && state.lastSeen > 0 && now - state.lastSeen > STALE_AFTER_MS;
}

// ── Status endpoint ───────────────────────────────────────────────────────

let inflight: Promise<void> | null = null;

export function refreshStatus(): Promise<void> {
  if (inflight) return inflight;
  inflight = (async () => {
    try {
      const res = await fetch(STATUS_URL, { headers: { Accept: 'application/json' } });
      if (!res.ok) return;
      const data = (await res.json()) as {
        read_only?: unknown;
        protect_radio?: unknown;
        queue_held?: unknown;
      };
      set({
        readOnly: data.read_only === true,
        protected: data.protect_radio === true,
        queueHeld:
          typeof data.queue_held === 'string' && data.queue_held.trim()
            ? data.queue_held.trim()
            : null,
        statusLoaded: true,
      });
    } catch {
      // Offline or the server is restarting: keep the last known state.
    } finally {
      inflight = null;
    }
  })();
  return inflight;
}

let pollTimer: number | null = null;

function subscribe(fn: () => void) {
  listeners.add(fn);
  if (listeners.size === 1) {
    void refreshStatus();
    pollTimer = window.setInterval(() => void refreshStatus(), STATUS_REFRESH_MS);
  }
  return () => {
    listeners.delete(fn);
    if (listeners.size === 0 && pollTimer !== null) {
      window.clearInterval(pollTimer);
      pollTimer = null;
    }
  };
}

const getSnapshot = () => snapshot;

/** The authoritative view of what the app can do right now. */
export function useCapabilities(): Capabilities {
  return useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
}

/** True while the server answers. Ignores short blips (under `graceMs`). */
export function useServerReachable(graceMs = 2000): boolean {
  const live = useCapabilities().serverReachable;
  // Start hopeful: the first connect gets the same grace as a blip.
  const [shown, setShown] = useState(true);
  useEffect(() => {
    if (live) {
      setShown(true);
      return;
    }
    const timer = window.setTimeout(() => setShown(false), graceMs);
    return () => window.clearTimeout(timer);
  }, [live, graceMs]);
  return live || shown;
}

/** Tests only: forget everything. */
export function _resetCapabilitiesForTests(patch: Partial<InternalState> = {}) {
  if (pollTimer !== null) window.clearInterval(pollTimer);
  pollTimer = null;
  inflight = null;
  lastOnlineWrite = 0;
  state = { ...initial(), ...patch };
  snapshot = toCapabilities(state);
  listeners.forEach((fn) => fn());
}
