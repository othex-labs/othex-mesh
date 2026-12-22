import type { DirectoryNode, NodeMeta } from './networkApi';

/** Othex: pure helpers for the Nodes list (filters, counts, sort, distance). */

export const STALE_AFTER_SECONDS = 7 * 86400;

export type NodeFilterId =
  | 'all'
  | 'favorites'
  | 'repeaters'
  | 'clients'
  | 'rooms'
  | 'sensors'
  | 'stale';

export const NODE_FILTERS: { id: NodeFilterId; label: string; types?: number[] }[] = [
  { id: 'all', label: 'All' },
  { id: 'favorites', label: 'Favorites' },
  { id: 'repeaters', label: 'Repeaters', types: [2] },
  { id: 'clients', label: 'Clients', types: [1] },
  { id: 'rooms', label: 'Rooms', types: [3] },
  { id: 'sensors', label: 'Sensors', types: [4] },
  { id: 'stale', label: 'Quiet · 7d' },
];

/** Row badge and its full meaning for nodes past STALE_AFTER_SECONDS. */
export const QUIET_BADGE = 'Quiet';
export const QUIET_TITLE = 'Not heard in 7 days';

export type NodeSortId = 'last_heard' | 'name' | 'distance' | 'snr' | 'hops' | 'traffic';

export const NODE_SORTS: { id: NodeSortId; label: string }[] = [
  { id: 'last_heard', label: 'Last heard' },
  { id: 'name', label: 'Name' },
  { id: 'distance', label: 'Distance' },
  { id: 'snr', label: 'Signal' },
  { id: 'hops', label: 'Hops' },
  { id: 'traffic', label: 'Carries most traffic' },
];

/** Packets each repeater relayed for us, by lowercase public key. */
export type RelayCounts = ReadonlyMap<string, number>;

export function relayCounts(
  repeaters: readonly { public_key: string; carried: number }[] | null | undefined
): Map<string, number> {
  const out = new Map<string, number>();
  for (const r of repeaters ?? []) {
    const k = r.public_key.toLowerCase();
    out.set(k, (out.get(k) ?? 0) + r.carried);
  }
  return out;
}

export function relaysText(n: number | null | undefined): string {
  if (n == null) return '—';
  return `${n.toLocaleString()} relay${n === 1 ? '' : 's'}`;
}

export interface Place {
  lat: number | null | undefined;
  lon: number | null | undefined;
}

export function hasPlace(p: Place | null | undefined): p is { lat: number; lon: number } {
  return (
    p != null &&
    typeof p.lat === 'number' &&
    typeof p.lon === 'number' &&
    Number.isFinite(p.lat) &&
    Number.isFinite(p.lon) &&
    !(p.lat === 0 && p.lon === 0) &&
    Math.abs(p.lat) <= 90 &&
    Math.abs(p.lon) <= 180
  );
}

/** Great-circle distance in km, or null when either end has no place. */
export function distanceKm(
  a: Place | null | undefined,
  b: Place | null | undefined
): number | null {
  if (!hasPlace(a) || !hasPlace(b)) return null;
  const rad = Math.PI / 180;
  const dLat = (b.lat - a.lat) * rad;
  const dLon = (b.lon - a.lon) * rad;
  const h =
    Math.sin(dLat / 2) ** 2 +
    Math.cos(a.lat * rad) * Math.cos(b.lat * rad) * Math.sin(dLon / 2) ** 2;
  return 2 * 6371 * Math.asin(Math.min(1, Math.sqrt(h)));
}

export function isStale(lastHeard: number | null | undefined, now = Date.now() / 1000): boolean {
  return lastHeard == null || now - lastHeard > STALE_AFTER_SECONDS;
}

export type FavoriteSet = ReadonlySet<string>;

export function favoriteSet(meta: NodeMeta[] | null | undefined): Set<string> {
  return new Set((meta ?? []).filter((m) => m.favorite).map((m) => m.public_key.toLowerCase()));
}

function matchesFilter(
  n: DirectoryNode,
  id: NodeFilterId,
  favorites: FavoriteSet,
  now: number
): boolean {
  if (id === 'all') return true;
  if (id === 'favorites') return favorites.has((n.public_key ?? '').toLowerCase());
  if (id === 'stale') return isStale(n.last_heard, now);
  const types = NODE_FILTERS.find((f) => f.id === id)?.types;
  return types ? types.includes(n.type ?? 0) : true;
}

function matchesQuery(n: DirectoryNode, q: string): boolean {
  if (!q) return true;
  return (
    (n.name ?? '').toLowerCase().includes(q) || (n.public_key ?? '').toLowerCase().startsWith(q)
  );
}

/** Count per filter chip for the current search text. */
export function filterCounts(
  nodes: DirectoryNode[],
  query: string,
  favorites: FavoriteSet = new Set(),
  now = Date.now() / 1000
): Record<NodeFilterId, number> {
  const q = query.trim().toLowerCase();
  const counts = Object.fromEntries(NODE_FILTERS.map((f) => [f.id, 0])) as Record<
    NodeFilterId,
    number
  >;
  for (const n of nodes) {
    if (!matchesQuery(n, q)) continue;
    for (const f of NODE_FILTERS) if (matchesFilter(n, f.id, favorites, now)) counts[f.id] += 1;
  }
  return counts;
}

export function filterNodeList(
  nodes: DirectoryNode[],
  query: string,
  filter: NodeFilterId | string,
  favorites: FavoriteSet = new Set(),
  now = Date.now() / 1000
): DirectoryNode[] {
  const q = query.trim().toLowerCase();
  const id = (NODE_FILTERS.some((f) => f.id === filter) ? filter : 'all') as NodeFilterId;
  return nodes.filter((n) => matchesQuery(n, q) && matchesFilter(n, id, favorites, now));
}

/**
 * Sort a copy. Blanks always go last; ties fall back to last heard, then name.
 * Last heard and signal sort high to low; name, distance and hops low to high.
 */
export function sortNodes(
  nodes: DirectoryNode[],
  sort: NodeSortId,
  from?: Place | null,
  relays?: RelayCounts | null
): DirectoryNode[] {
  const name = (n: DirectoryNode) => (n.name ?? n.public_key ?? '').toLowerCase();
  const tie = (a: DirectoryNode, b: DirectoryNode) =>
    (b.last_heard ?? -Infinity) - (a.last_heard ?? -Infinity) || name(a).localeCompare(name(b));
  const by = (
    value: (n: DirectoryNode) => number | null,
    dir: 1 | -1
  ): ((a: DirectoryNode, b: DirectoryNode) => number) => {
    return (a, b) => {
      const va = value(a);
      const vb = value(b);
      if (va == null && vb == null) return tie(a, b);
      if (va == null) return 1;
      if (vb == null) return -1;
      return (va - vb) * dir || tie(a, b);
    };
  };
  const list = [...nodes];
  switch (sort) {
    case 'name':
      return list.sort((a, b) => name(a).localeCompare(name(b)) || tie(a, b));
    case 'distance':
      return list.sort(by((n) => distanceKm(from, n), 1));
    case 'snr':
      return list.sort(by((n) => n.snr, -1));
    case 'hops':
      return list.sort(by((n) => n.hops, 1));
    case 'traffic':
      // Nodes that relayed nothing for us go with the blanks, last.
      return list.sort(by((n) => relays?.get((n.public_key ?? '').toLowerCase()) || null, -1));
    case 'last_heard':
    default:
      return list.sort(by((n) => n.last_heard, -1));
  }
}

/** 0-4 bars for a signal meter. */
export function signalBars(snr: number | null | undefined): number {
  if (snr == null || !Number.isFinite(snr)) return 0;
  if (snr >= 5) return 4;
  if (snr >= 0) return 3;
  if (snr >= -7) return 2;
  return 1;
}

export function hopsText(hops: number | null | undefined): string {
  if (hops == null) return '—';
  return hops === 0 ? 'Direct' : `${hops} hop${hops === 1 ? '' : 's'}`;
}

export interface MapNeighbor {
  lat: number;
  lon: number;
  name: string | null;
  pubkey_prefix: string;
  public_key: string;
  snr: number;
}

/**
 * Neighbors for the node's mini-map: links from both "heard by" and "hears",
 * one marker per node (the stronger reading wins), placed ones with a reading.
 */
export function mergeNeighbors(
  links: readonly {
    public_key: string;
    name?: string | null;
    lat?: number | null;
    lon?: number | null;
    snr?: number | null;
  }[]
): MapNeighbor[] {
  const byKey = new Map<string, MapNeighbor>();
  for (const l of links) {
    if (l.lat == null || l.lon == null || l.snr == null) continue;
    const key = l.public_key.toLowerCase();
    const seen = byKey.get(key);
    if (seen) {
      if (l.snr > seen.snr) seen.snr = l.snr;
      if (!seen.name && l.name) seen.name = l.name;
      continue;
    }
    byKey.set(key, {
      lat: l.lat,
      lon: l.lon,
      name: l.name ?? null,
      pubkey_prefix: key.slice(0, 12),
      public_key: key,
      snr: l.snr,
    });
  }
  return [...byKey.values()];
}
