import { useCallback, useSyncExternalStore } from 'react';

import type { RawPacket } from '../types';
import { getRawPacketObservationKey } from '../utils/rawPacketIdentity';
import {
  MAX_RAW_PACKET_STATS_OBSERVATIONS,
  summarizeRawPacketForStats,
  type RawPacketStatsObservation,
  type RawPacketStatsSessionState,
} from '../utils/rawPacketStats';

/**
 * Live radio traffic arrives continuously — every packet the node overhears, not
 * just our own conversations. Holding that stream in App state re-rendered the whole
 * tree (including the message list) on every packet, which made typing crawl in
 * conversations with a lot of history.
 *
 * The stream lives here instead, outside React, so only the views that actually read
 * packets (map, visualizer, raw feed, cracker) re-render when one arrives.
 */

export const MAX_RAW_PACKETS = 500;

/**
 * How often packet-heavy views (the Packets screen) repaint at most. The store itself
 * stays synchronous; only the throttled hooks below coalesce a burst into one render.
 */
export const PACKET_VIEW_FLUSH_MS = 150;

/**
 * A bounded FIFO with an identity Set beside it. Dedupe is a Set lookup instead of a
 * scan of the whole buffer (the stats session holds up to 20k observations), and the
 * Set is kept in step as the oldest entries fall off the front. `items` is replaced,
 * never mutated, on every change: views compare snapshots with Object.is.
 */
export class BoundedUniqueQueue<T> {
  private snapshot: T[] = [];
  private readonly keys = new Set<string>();

  constructor(private readonly keyOf: (item: T) => string) {}

  get items(): T[] {
    return this.snapshot;
  }

  get size(): number {
    return this.snapshot.length;
  }

  has(key: string): boolean {
    return this.keys.has(key);
  }

  /**
   * Append unless the key is already held. `cap` below 1 means unbounded. Returns whether
   * the item was added and how many old items were evicted to make room.
   */
  push(item: T, cap: number): { added: boolean; evicted: number } {
    const key = this.keyOf(item);
    if (this.keys.has(key)) {
      return { added: false, evicted: 0 };
    }
    const prev = this.snapshot;
    // Oldest first: drop from the front so the newest `cap` items remain.
    const overflow = cap >= 1 ? Math.max(0, prev.length + 1 - Math.floor(cap)) : 0;
    for (let i = 0; i < overflow; i++) {
      this.keys.delete(this.keyOf(prev[i]));
    }
    const next = prev.slice(overflow);
    next.push(item);
    this.keys.add(key);
    this.snapshot = next;
    return { added: true, evicted: overflow };
  }

  /** Install a copy of `items` (seeding). */
  replace(items: readonly T[]): void {
    this.snapshot = [...items];
    this.keys.clear();
    for (const item of this.snapshot) {
      this.keys.add(this.keyOf(item));
    }
  }

  clear(): void {
    this.snapshot = [];
    this.keys.clear();
  }
}

function createStatsSession(): RawPacketStatsSessionState {
  return {
    sessionStartedAt: Date.now(),
    totalObservedPackets: 0,
    trimmedObservationCount: 0,
    observations: [],
  };
}

const packetQueue = new BoundedUniqueQueue<RawPacket>(getRawPacketObservationKey);
const observationQueue = new BoundedUniqueQueue<RawPacketStatsObservation>(
  (observation) => observation.observationKey
);
let statsSession: RawPacketStatsSessionState = createStatsSession();
let feedSnapshot: RawPacketFeedSnapshot = { packets: packetQueue.items, statsSession };
const listeners = new Set<() => void>();

/** Packets and session stats together, so one view can follow both with one subscription. */
export interface RawPacketFeedSnapshot {
  packets: RawPacket[];
  statsSession: RawPacketStatsSessionState;
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

function emit(): void {
  if (feedSnapshot.packets !== packetQueue.items || feedSnapshot.statsSession !== statsSession) {
    feedSnapshot = { packets: packetQueue.items, statsSession };
  }
  for (const listener of listeners) {
    listener();
  }
}

/**
 * Subscribe with a leading-edge throttle: the first change repaints at once, later ones
 * inside the interval are coalesced into a single trailing call.
 */
export function subscribeThrottled(listener: () => void, intervalMs: number): () => void {
  let last = Number.NEGATIVE_INFINITY;
  let timer: ReturnType<typeof setTimeout> | null = null;
  const fire = () => {
    timer = null;
    last = Date.now();
    listener();
  };
  const unsubscribe = subscribe(() => {
    if (timer !== null) return;
    const wait = intervalMs - (Date.now() - last);
    if (wait <= 0) {
      fire();
    } else {
      timer = setTimeout(fire, wait);
    }
  });
  return () => {
    unsubscribe();
    if (timer !== null) clearTimeout(timer);
  };
}

/** Record one observed packet into both the rolling buffer and the session stats. */
export function recordRawPacket(packet: RawPacket, maxPackets: number = MAX_RAW_PACKETS): void {
  const key = getRawPacketObservationKey(packet);
  const { added } = packetQueue.push(packet, maxPackets);

  let statsChanged = false;
  // Decode for stats only for an observation we have not summarized yet.
  if (!observationQueue.has(key)) {
    const { evicted } = observationQueue.push(
      summarizeRawPacketForStats(packet),
      MAX_RAW_PACKET_STATS_OBSERVATIONS
    );
    statsSession = {
      ...statsSession,
      totalObservedPackets: statsSession.totalObservedPackets + 1,
      trimmedObservationCount: statsSession.trimmedObservationCount + evicted,
      observations: observationQueue.items,
    };
    statsChanged = true;
  }

  if (!added && !statsChanged) {
    return;
  }
  emit();
}

/**
 * Drop the buffered packets on reconnect — we may have missed traffic while offline.
 * Session stats deliberately survive: they describe the whole observation session.
 */
export function clearRawPackets(): void {
  if (packetQueue.size === 0) {
    return;
  }
  packetQueue.clear();
  emit();
}

/** Full reset, including session stats. Used by tests to isolate cases. */
export function resetRawPacketStore(): void {
  packetQueue.clear();
  observationQueue.clear();
  statsSession = { ...createStatsSession(), observations: observationQueue.items };
  emit();
}

/**
 * Install a specific stream/stats snapshot. Exists so tests can drive the views
 * from fixed fixtures — including stats shapes that a live packet feed would take
 * minutes to produce — without reintroducing prop drilling through the app tree.
 */
export function seedRawPacketStore(next: {
  packets?: RawPacket[];
  statsSession?: RawPacketStatsSessionState;
}): void {
  // Copy rather than alias. The whole store rests on "a snapshot is immutable, and its
  // identity changes only when its contents do". Holding the caller's array would let
  // them mutate the live snapshot in place, and because useSyncExternalStore compares
  // snapshots with Object.is, React would then bail out of every subsequent render —
  // leaving the UI permanently disagreeing with getRawPackets() and no way to tell why.
  if (next.packets) {
    packetQueue.replace(next.packets);
  }
  if (next.statsSession) {
    observationQueue.replace(next.statsSession.observations);
    statsSession = {
      ...next.statsSession,
      observations: observationQueue.items,
    };
  }
  emit();
}

export function getRawPackets(): RawPacket[] {
  return packetQueue.items;
}

export function getRawPacketStatsSession(): RawPacketStatsSessionState {
  return statsSession;
}

export function useRawPackets(): RawPacket[] {
  return useSyncExternalStore(subscribe, getRawPackets);
}

export function useRawPacketStatsSession(): RawPacketStatsSessionState {
  return useSyncExternalStore(subscribe, getRawPacketStatsSession);
}

export function getRawPacketFeedSnapshot(): RawPacketFeedSnapshot {
  return feedSnapshot;
}

/**
 * Packets + stats for the Packets screen, repainting at most every `intervalMs`.
 * The first change after a quiet spell shows at once; a burst lands as one render.
 */
export function useRawPacketFeedThrottled(
  intervalMs: number = PACKET_VIEW_FLUSH_MS
): RawPacketFeedSnapshot {
  const subscribeToFeed = useCallback(
    (listener: () => void) => subscribeThrottled(listener, intervalMs),
    [intervalMs]
  );
  return useSyncExternalStore(subscribeToFeed, getRawPacketFeedSnapshot);
}
