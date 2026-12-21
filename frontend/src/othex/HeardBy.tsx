import { useEffect, useState } from 'react';

import { cn } from '@/lib/utils';

import { hasManyRadios } from './radioChoice';
import { useRadios } from './useRadios';

/** One radio's record of a message: heard on air, received as a DM, or sent. */
export interface HeardRow {
  radio_id: number;
  label: string;
  is_primary: boolean;
  kind: 'heard' | 'received' | 'sent';
  path: string;
  path_len: number | null;
  snr: number | null;
  rssi: number | null;
  heard_at: number;
}

const HEARD_URL = './api/othex/radios/heard';
const BATCH_MS = 40;
const MAX_IDS = 200;
/** Most messages whose rows are kept; the oldest looked-at go first (never one on screen). */
export const MAX_CACHED = 600;

interface Entry {
  rows: HeardRow[];
  version: string;
  gen: number;
}

interface Asked {
  id: number;
  version: string;
  gen: number;
  seq: number;
}

const cache = new Map<number, Entry>();
const wanted = new Map<number, string>();
const waiters = new Map<number, Set<() => void>>();
// Bumped when the server says a message gained a heard-by row: older answers are stale.
const gens = new Map<number, number>();
// The newest request per message; an answer to an older one is dropped.
const latest = new Map<number, number>();
const inFlight = new Map<number, Asked>();
let seq = 0;
let flushTimer: ReturnType<typeof setTimeout> | null = null;

async function flush(): Promise<void> {
  flushTimer = null;
  const batch: Asked[] = Array.from(wanted.entries()).map(([id, version]) => ({
    id,
    version,
    gen: gens.get(id) ?? 0,
    seq: latest.get(id) ?? 0,
  }));
  wanted.clear();
  for (const asked of batch) inFlight.set(asked.id, asked);
  for (let i = 0; i < batch.length; i += MAX_IDS) {
    const part = batch.slice(i, i + MAX_IDS);
    let data: Record<string, HeardRow[]> | null = null;
    try {
      const res = await fetch(`${HEARD_URL}?ids=${part.map((a) => a.id).join(',')}`, {
        headers: { Accept: 'application/json' },
      });
      if (res.ok) data = (await res.json()) as Record<string, HeardRow[]>;
    } catch {
      // Server unreachable: try again on the next render that asks.
    }
    for (const asked of part) {
      if (inFlight.get(asked.id) === asked) inFlight.delete(asked.id);
      // a newer request (new version or a heard-by change) answers instead
      if (data === null || latest.get(asked.id) !== asked.seq) continue;
      const rows = data[String(asked.id)] ?? [];
      cache.delete(asked.id); // re-insert: newest last, for the trim below
      cache.set(asked.id, { rows, version: asked.version, gen: asked.gen });
      waiters.get(asked.id)?.forEach((fn) => fn());
    }
    trimCache();
  }
}

/** Keep the caches bounded during a long session; rows on screen always stay. */
function trimCache(): void {
  if (cache.size <= MAX_CACHED) return;
  for (const id of cache.keys()) {
    if (cache.size <= MAX_CACHED) break;
    if (waiters.has(id) || wanted.has(id) || inFlight.has(id)) continue;
    cache.delete(id);
    gens.delete(id);
    latest.delete(id);
  }
}

/**
 * Heard-by rows for a message, batched with every other message on screen.
 * Change `version` (for example the ack count or path count) to fetch again.
 */
export function requestHeard(messageId: number, version = ''): HeardRow[] | undefined {
  const hit = cache.get(messageId);
  const gen = gens.get(messageId) ?? 0;
  if (!hit || hit.version !== version || hit.gen !== gen) {
    const flying = inFlight.get(messageId);
    const same = flying && flying.version === version && flying.gen === gen;
    if (!same && wanted.get(messageId) !== version) {
      wanted.set(messageId, version);
      latest.set(messageId, ++seq);
      if (flushTimer === null) flushTimer = setTimeout(() => void flush(), BATCH_MS);
    }
  }
  return hit?.rows;
}

/**
 * A radio recorded a new heard-by row for this message (websocket "othex_heard"):
 * refetch it when it is on screen, else forget the cached rows.
 */
export function invalidateHeard(messageId: number): void {
  if (!Number.isFinite(messageId)) return;
  const known =
    cache.has(messageId) ||
    waiters.has(messageId) ||
    wanted.has(messageId) ||
    inFlight.has(messageId);
  if (!known) return;
  gens.set(messageId, (gens.get(messageId) ?? 0) + 1);
  if (waiters.has(messageId)) {
    const version =
      wanted.get(messageId) ?? inFlight.get(messageId)?.version ?? cache.get(messageId)?.version;
    requestHeard(messageId, version ?? '');
  } else {
    cache.delete(messageId);
    wanted.delete(messageId);
    latest.set(messageId, ++seq); // an answer still on its way is stale now
  }
}

export function useHeardBy(
  messageId: number,
  version = '',
  enabled = true
): HeardRow[] | undefined {
  const [, bump] = useState(0);
  useEffect(() => {
    if (!enabled) return;
    const fn = () => bump((n) => n + 1);
    let set = waiters.get(messageId);
    if (!set) waiters.set(messageId, (set = new Set()));
    set.add(fn);
    requestHeard(messageId, version);
    return () => {
      set.delete(fn);
      if (set.size === 0) waiters.delete(messageId);
    };
  }, [messageId, version, enabled]);
  return enabled ? cache.get(messageId)?.rows : undefined;
}

function uniqueLabels(rows: HeardRow[]): string {
  const labels = Array.from(new Set(rows.map((r) => r.label)));
  // compact: two names at most, then "+N" (the tooltip lists them all)
  return labels.length > 2 ? `${labels[0]} +${labels.length - 1}` : labels.join(', ');
}

function describe(row: HeardRow): string {
  const bits: string[] = [];
  if (row.kind === 'sent') bits.push('sent');
  else if (row.path_len !== null) bits.push(row.path_len === 0 ? 'direct' : `${row.path_len} hops`);
  if (row.snr !== null) bits.push(`SNR ${row.snr}`);
  return bits.length ? `${row.label}: ${bits.join(', ')}` : row.label;
}

/** The short text the chat shows, or null when there is nothing to say. */
export function heardByText(rows: HeardRow[], outgoing: boolean, isDirect: boolean): string | null {
  if (rows.length === 0) return null;
  const sent = rows.filter((r) => r.kind === 'sent');
  if (outgoing) return sent.length ? `via ${uniqueLabels(sent)}` : null;
  if (isDirect) {
    // only the radio whose own key received it; another radio merely hearing the
    // packet is not the receiving identity
    const received = rows.filter((r) => r.kind === 'received');
    return received.length ? `via ${uniqueLabels(received)}` : null;
  }
  const heard = rows.filter((r) => r.kind !== 'sent');
  return heard.length ? `heard by ${uniqueLabels(heard)}` : null;
}

interface HeardByProps {
  messageId: number;
  outgoing: boolean;
  /** Direct message (PRIV) or channel message (CHAN). */
  type: 'PRIV' | 'CHAN';
  /** Bump to refetch, for example `${acked}:${paths.length}`. */
  version?: string;
  className?: string;
}

/**
 * Othex: "heard by Main radio, Truck radio" on channel messages and "via Truck radio"
 * on direct messages and our own sends. Shows only when the profile has several radios.
 */
export function HeardBy({ messageId, outgoing, type, version = '', className }: HeardByProps) {
  const radios = useRadios();
  const many = hasManyRadios(radios);
  const rows = useHeardBy(messageId, version, many);
  if (!many || !rows) return null;
  const text = heardByText(rows, outgoing, type === 'PRIV');
  if (!text) return null;
  return (
    <span
      className={cn('ml-2 whitespace-nowrap text-[0.8125rem] text-muted-foreground', className)}
      title={rows.map(describe).join('\n')}
    >
      {text}
    </span>
  );
}

/** Test helper. */
export function resetHeardCache(): void {
  cache.clear();
  wanted.clear();
  waiters.clear();
  gens.clear();
  latest.clear();
  inFlight.clear();
  seq = 0;
  if (flushTimer !== null) clearTimeout(flushTimer);
  flushTimer = null;
}

export default HeardBy;
