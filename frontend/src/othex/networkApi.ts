import { useCallback, useEffect, useRef, useState } from 'react';

import {
  analyzerSwitchEpoch,
  analyzerSwitchLive,
  getAnalyzerLookups,
  noteAnalyzerSwitchRead,
  onAnalyzerSwitch,
  onAnalyzerSwitchWord,
} from './chat/meshHeard';

/** Othex: client for the network-view endpoints under /api/othex. */

const BASE = './api/othex';

async function getJson<T>(path: string, signal?: AbortSignal, init?: RequestInit): Promise<T> {
  const res = await fetch(`${BASE}${path}`, {
    ...init,
    headers: {
      Accept: 'application/json',
      ...(init?.body ? { 'Content-Type': 'application/json' } : {}),
    },
    signal,
  });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = (await res.json()) as { detail?: string };
      if (body.detail) detail = body.detail;
    } catch {
      // keep statusText
    }
    throw new Error(detail || `HTTP ${res.status}`);
  }
  return (await res.json()) as T;
}

export interface NodeSummary {
  public_key: string | null;
  name: string | null;
  type: number | null;
  lat: number | null;
  lon: number | null;
  last_heard: number | null;
}

export interface HopCandidate extends NodeSummary {
  distance_prev_km: number | null;
  distance_next_km: number | null;
  rejected: boolean;
  reason: string | null;
}

export interface ResolvedHop extends NodeSummary {
  index: number;
  prefix: string;
  method: 'unique' | 'nearest_previous' | 'nearest_next' | 'most_recent' | null;
  ambiguous: boolean;
  distance_km: number | null;
  snr: number | null;
  rssi: number | null;
  candidates: HopCandidate[];
}

export interface HeardPath {
  path: string;
  path_len: number | null;
  heard_count: number;
  first_heard: number | null;
  last_heard: number | null;
  snr: number | null;
  rssi: number | null;
  best_snr: number | null;
  hops: ResolvedHop[];
  to_receiver_km: number | null;
  total_km: number | null;
  complete: boolean;
  /** The radio that heard this route (extra radios differ from the report's). */
  receiver?: NodeSummary | null;
}

export interface HeardByRow {
  radio: string | null;
  path: string | null;
  path_len: number | null;
  snr: number | null;
  rssi: number | null;
  heard_at: number | null;
}

export interface MessagePathReport {
  message_id: number;
  outgoing: boolean;
  sender: NodeSummary;
  receiver: NodeSummary;
  packet_hash: string | null;
  paths: HeardPath[];
  heard_count: number;
  heard_by: HeardByRow[];
}

export type LinkQuality = 'good' | 'fair' | 'poor' | 'unknown';

export interface GraphNode extends NodeSummary {
  is_self: boolean;
}

export interface GraphEdge {
  source: string;
  target: string;
  count: number;
  last_heard: number | null;
  snr: number | null;
  quality: LinkQuality;
}

export interface NetworkGraph {
  self_key: string | null;
  nodes: GraphNode[];
  edges: GraphEdge[];
  days: number;
  /** Set when the graph was asked for by hours (the map's window). */
  hours?: number | null;
  /** Messages read for this graph, and the cap (counts are estimates past it). */
  messages_read?: number;
  message_limit?: number;
}

/** One stored observation of a node as the last hop into one of our radios. */
export interface SignalPoint {
  at: number;
  snr: number | null;
  rssi: number | null;
  radio: string | null;
}

export interface SignalHistory {
  public_key: string;
  days: number;
  points: SignalPoint[];
  count: number;
  /** True when older points were left out to keep the answer small. */
  truncated: boolean;
  snr_min: number | null;
  snr_max: number | null;
  snr_avg: number | null;
  last_at: number | null;
}

/** Per-node favorite flag and private note (kept on the server, never sent on air). */
export interface NodeMeta {
  public_key: string;
  favorite: boolean;
  note: string;
  updated_at: number | null;
  /** 1.2.0: seconds of silence before this favorite counts as quiet; null = from its usual gap. */
  quiet_after?: number | null;
  /** 1.2.0: when the watch marked it quiet; null while it is heard. */
  quiet_since?: number | null;
}

export interface NodeMetaUpdate {
  favorite?: boolean;
  note?: string;
  /** 1.2.0: seconds (15 min to 30 days); 0 = automatic. */
  quiet_after?: number;
}

export const NODE_NOTE_MAX = 280;

export interface DirectoryNode extends NodeSummary {
  first_seen: number | null;
  last_advert: number | null;
  hops: number | null;
  adverts_heard: number;
  snr: number | null;
}

export interface NodeLink extends Partial<NodeSummary> {
  public_key: string;
  count: number;
  last_heard: number | null;
  snr: number | null;
  quality: LinkQuality;
}

export interface AdvertPath {
  path_hex: string;
  path_len: number;
  heard_count: number;
  first_seen: number;
  last_seen: number;
  hops: ResolvedHop[];
}

export interface NodeDetail {
  contact: Record<string, unknown> & {
    public_key: string;
    name: string | null;
    type: number;
    lat: number | null;
    lon: number | null;
    last_seen: number | null;
    last_advert: number | null;
    first_seen: number | null;
  };
  advert_paths: AdvertPath[];
  heard_by: NodeLink[];
  hears: NodeLink[];
  days: number;
}

export interface AnalyzerObservation {
  observer: string | null;
  region: string | null;
  snr: number | null;
  rssi: number | null;
  path: string | null;
  resolved_path: unknown;
  timestamp: string | number | null;
}

export interface AnalyzerPacket {
  available: boolean;
  hash: string;
  found: boolean;
  observation_count: number;
  first_seen?: string | number | null;
  observations: AnalyzerObservation[];
  url: string | null;
  error?: string;
  /** 1.2.0: the analyzer lookups switch is off; nothing was asked. */
  lookups_off?: boolean;
  detail?: string;
}

export interface AnalyzerNodes {
  available: boolean;
  search: string;
  nodes: {
    public_key: string;
    name: string | null;
    role: string | null;
    lat: number | null;
    lon: number | null;
    last_heard: string | number | null;
    url: string | null;
  }[];
  error?: string;
  lookups_off?: boolean;
  detail?: string;
}

export const othexApi = {
  messagePath: (id: number, signal?: AbortSignal) =>
    getJson<MessagePathReport>(`/messages/${id}/path`, signal),
  graph: (days = 7, signal?: AbortSignal) =>
    getJson<NetworkGraph>(`/network/graph?days=${days}`, signal),
  /** Graph for the last `hours` hours (the map's own time window). */
  graphHours: (hours: number, signal?: AbortSignal) =>
    getJson<NetworkGraph>(`/network/graph?hours=${Math.max(1, Math.ceil(hours))}`, signal),
  signalHistory: (publicKey: string, days = 7, signal?: AbortSignal) =>
    getJson<SignalHistory>(
      `/nodes/${encodeURIComponent(publicKey)}/signal-history?days=${days}`,
      signal
    ),
  nodeMeta: (signal?: AbortSignal) => getJson<NodeMeta[]>('/node-meta', signal),
  saveNodeMeta: (publicKey: string, update: NodeMetaUpdate, signal?: AbortSignal) =>
    getJson<NodeMeta>(`/node-meta/${encodeURIComponent(publicKey)}`, signal, {
      method: 'PUT',
      body: JSON.stringify(update),
    }),
  nodes: (days = 30, signal?: AbortSignal) =>
    getJson<DirectoryNode[]>(`/nodes?days=${days}`, signal),
  node: (publicKey: string, signal?: AbortSignal) =>
    getJson<NodeDetail>(`/nodes/${encodeURIComponent(publicKey)}`, signal),
  analyzerPacket: (hash: string, signal?: AbortSignal) =>
    getJson<AnalyzerPacket>(`/analyzer/packet/${encodeURIComponent(hash)}`, signal),
  analyzerNodes: (search: string, signal?: AbortSignal) =>
    getJson<AnalyzerNodes>(`/analyzer/nodes?search=${encodeURIComponent(search)}`, signal),
  status: (signal?: AbortSignal) => getJson<OthexStatus>('/status', signal),
};

/** GET /api/othex/status. protect_radio may be missing on an older server. */
export interface OthexStatus {
  read_only: boolean;
  protect_radio?: boolean;
  blocked_commands: unknown[];
}

export const ANALYZER_URL = 'https://analyzer.mc.flmesh.us';

export function analyzerNodeUrl(publicKey: string): string {
  return `${ANALYZER_URL}/#/nodes/${publicKey.toLowerCase()}`;
}

export function analyzerPacketUrl(hash: string): string {
  return `${ANALYZER_URL}/#/packets/${hash.toLowerCase()}`;
}

/** A full 64-hex public key: the only thing a node page (ours or the analyzer's) is built from. */
export function isFullPublicKey(key: string | null | undefined): key is string {
  return typeof key === 'string' && /^[0-9a-f]{64}$/i.test(key);
}

/** The analyzer's node page, or null for a prefix, a name or anything else ambiguous. */
export function analyzerNodeUrlFor(key: string | null | undefined): string | null {
  return isFullPublicKey(key) ? analyzerNodeUrl(key) : null;
}

// 1.2.0: the analyzer lookups switch as links see it. Only a switch event heard over
// the socket that is open now is the live word (not a chat answer, not an event from
// before the socket went down). Until one is heard, each link that mounts reads the
// server again (one shared request at a time); unknown counts as off. A read that
// something newer overtook (see analyzerSwitchEpoch) is never shared or used.
let lookupsRead: { epoch: number; read: Promise<boolean | null> } | null = null;

/** The server's switch, or null when it did not answer; shares a request on the way. */
function readLookups(): Promise<boolean | null> {
  const epoch = analyzerSwitchEpoch();
  if (lookupsRead?.epoch !== epoch) {
    const read: Promise<boolean | null> = getAnalyzerLookups()
      .then((on) => {
        // Cached chat records follow it too (their links hide when it reads off).
        noteAnalyzerSwitchRead(on, epoch);
        return on;
      })
      .catch(() => null)
      .finally(() => {
        if (lookupsRead?.read === read) lookupsRead = null;
      });
    lookupsRead = { epoch, read };
  }
  return lookupsRead.read;
}

/**
 * Are analyzer lookups on? Links to the analyzer show only while they are, the way
 * the chat chip and the path dialog hide theirs (the server answers `lookups_off`).
 */
export function useAnalyzerLookupsOn(): boolean {
  const [on, setOn] = useState<boolean>(() => analyzerSwitchLive() === true);
  useEffect(() => {
    let live = true;
    const follow = (value: boolean) => {
      if (live) setOn(value);
    };
    const stop = onAnalyzerSwitch(follow);
    // A fresh word after a reconnect also counts when it did not change the switch:
    // this link may have read "off" (or nothing) while the socket was down.
    const stopWord = onAnalyzerSwitchWord(follow);
    const heard = analyzerSwitchLive();
    if (heard !== null) {
      setOn(heard);
    } else {
      const epoch = analyzerSwitchEpoch();
      void readLookups().then((value) => {
        // Anything heard meanwhile (a change, a fresh word, the socket going down or
        // coming back) is newer than this read: the listeners have the latest word.
        if (live && analyzerSwitchEpoch() === epoch) setOn(value === true);
      });
    }
    return () => {
      live = false;
      stop();
      stopWord();
    };
  }, []);
  return on;
}

/** Tests only. */
export function resetAnalyzerLookupsForTests(): void {
  lookupsRead = null;
}

/**
 * Whether the server lets this page write to the radio. 'loading' and 'error'
 * mean unknown: callers keep write controls off until 'writable' is confirmed.
 */
export type RadioWriteStatus = 'loading' | 'error' | 'read_only' | 'writable';

type StatusState = { phase: 'loading' } | { phase: 'error' } | { phase: 'ok'; status: OthexStatus };

/** One status fetch per mount; 'error' when the server cannot be asked. */
function useOthexStatus(): StatusState {
  const [state, setState] = useState<StatusState>({ phase: 'loading' });
  useEffect(() => {
    const ctrl = new AbortController();
    othexApi
      .status(ctrl.signal)
      .then((s) => {
        if (!ctrl.signal.aborted) setState(s ? { phase: 'ok', status: s } : { phase: 'error' });
      })
      .catch(() => {
        if (!ctrl.signal.aborted) setState({ phase: 'error' });
      });
    return () => ctrl.abort();
  }, []);
  return state;
}

function writeStatusFrom(state: StatusState): RadioWriteStatus {
  if (state.phase !== 'ok') return state.phase;
  const flag = state.status.read_only;
  return flag === false ? 'writable' : flag === true ? 'read_only' : 'error';
}

export function useRadioWriteStatus(): RadioWriteStatus {
  return writeStatusFrom(useOthexStatus());
}

export const PROTECTED_NOTE =
  "Protected: the server keeps the radio's own lists. Change this on the radio.";
export const LISTS_READ_ONLY_NOTE = 'Listen only: the radio is read-only, so this is off.';

/**
 * Why changes to the radio's own contacts and channels (delete, bulk delete,
 * routing and flood-scope overrides) are off; null when they are allowed.
 * Fails closed: unknown status or a missing protect_radio flag counts as protected.
 */
export function radioListsLockNote(status: Partial<OthexStatus> | null): string | null {
  if (status?.read_only === true) return LISTS_READ_ONLY_NOTE;
  if (status?.read_only === false && status.protect_radio === false) return null;
  return PROTECTED_NOTE;
}

export function useRadioListsLock(): string | null {
  const state = useOthexStatus();
  return radioListsLockNote(state.phase === 'ok' ? state.status : null);
}

/** Read-only flag from the server (listen-only radio). Null while unknown or on error. */
export function useReadOnly(): boolean | null {
  const status = useRadioWriteStatus();
  return status === 'read_only' ? true : status === 'writable' ? false : null;
}

export interface OthexDataOptions {
  /**
   * Identity of the thing being loaded (for example a node's public key).
   * When it changes, the old data is dropped at once: it is never shown under
   * the new identity, even while the new request runs or after it fails.
   */
  key?: string | null;
  /** Skip loading and the refresh timer (for example while a layer is hidden). */
  paused?: boolean;
}

export interface OthexData<T> {
  data: T | null;
  error: string | null;
  loading: boolean;
  /** The `key` the current data belongs to (undefined when no key is used). */
  dataKey: string | null | undefined;
  /** When the current data arrived (ms), or null. */
  updatedAt: number | null;
  /** Load again now. */
  retry: () => void;
}

/**
 * Fetch once per dependency change; keeps the last good value while
 * refreshing the same identity, and drops it when `options.key` changes.
 */
export function useOthexData<T>(
  load: (signal: AbortSignal) => Promise<T>,
  deps: unknown[],
  refreshMs?: number,
  options: OthexDataOptions = {}
): OthexData<T> {
  const { key, paused = false } = options;
  const [state, setState] = useState<{
    key: string | null | undefined;
    data: T | null;
    updatedAt: number | null;
  }>({ key, data: null, updatedAt: null });
  const [error, setError] = useState<{ key: string | null | undefined; message: string } | null>(
    null
  );
  const [loading, setLoading] = useState(!paused);
  const [nonce, setNonce] = useState(0);
  const loadRef = useRef(load);
  loadRef.current = load;
  useEffect(() => {
    if (paused) {
      setLoading(false);
      return;
    }
    let ctrl: AbortController | null = null;
    const run = () => {
      // Only the newest request may update state: cancel the one before it.
      ctrl?.abort();
      const mine = new AbortController();
      ctrl = mine;
      setLoading(true);
      loadRef
        .current(mine.signal)
        .then((d) => {
          if (mine.signal.aborted) return;
          setState({ key, data: d, updatedAt: Date.now() });
          setError(null);
        })
        .catch((e: unknown) => {
          if (!mine.signal.aborted)
            setError({ key, message: e instanceof Error ? e.message : String(e) });
        })
        .finally(() => {
          if (!mine.signal.aborted) setLoading(false);
        });
    };
    run();
    const timer = refreshMs ? window.setInterval(run, refreshMs) : undefined;
    return () => {
      ctrl?.abort();
      if (timer) window.clearInterval(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, key, paused, nonce]);
  const retry = useCallback(() => setNonce((n) => n + 1), []);
  const same = state.key === key;
  return {
    data: same ? state.data : null,
    error: error && error.key === key ? error.message : null,
    loading: same ? loading : !paused,
    dataKey: same ? state.key : undefined,
    updatedAt: same ? state.updatedAt : null,
    retry,
  };
}
