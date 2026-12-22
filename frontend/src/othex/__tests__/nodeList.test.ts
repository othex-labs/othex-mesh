import { describe, expect, it } from 'vitest';

import {
  distanceKm,
  favoriteSet,
  filterCounts,
  filterNodeList,
  hopsText,
  isStale,
  mergeNeighbors,
  NODE_FILTERS,
  NODE_SORTS,
  relayCounts,
  relaysText,
  signalBars,
  sortNodes,
  STALE_AFTER_SECONDS,
} from '../nodeList';
import type { DirectoryNode } from '../networkApi';

const NOW = 1_800_000_000;

function node(over: Partial<DirectoryNode>): DirectoryNode {
  return {
    public_key: 'aa'.repeat(32),
    name: 'Node',
    type: 1,
    lat: null,
    lon: null,
    last_heard: NOW - 60,
    first_seen: NOW - 86400,
    last_advert: NOW - 60,
    hops: null,
    adverts_heard: 1,
    snr: null,
    ...over,
  };
}

const ridge = node({
  public_key: '11'.repeat(32),
  name: 'Ridge Relay',
  type: 2,
  hops: 0,
  snr: 6,
  lat: 40.45,
  lon: -99.85,
  last_heard: NOW - 30,
});
const fern = node({
  public_key: '22'.repeat(32),
  name: 'Fern Hollow',
  type: 1,
  hops: 2,
  snr: -3,
  lat: 41.0,
  lon: -99.4,
  last_heard: NOW - 600,
});
const attic = node({
  public_key: '33'.repeat(32),
  name: 'Attic Room',
  type: 3,
  hops: null,
  snr: null,
  last_heard: NOW - STALE_AFTER_SECONDS - 10,
});
const gauge = node({
  public_key: '44'.repeat(32),
  name: 'Creek Gauge',
  type: 4,
  hops: 1,
  snr: 1,
  last_heard: null,
});
const ALL = [attic, fern, gauge, ridge];

describe('nodeList', () => {
  it('sorts by last heard newest first with blanks last', () => {
    expect(sortNodes(ALL, 'last_heard').map((n) => n.name)).toEqual([
      'Ridge Relay',
      'Fern Hollow',
      'Attic Room',
      'Creek Gauge',
    ]);
  });

  it('sorts by name, signal, hops and distance', () => {
    expect(sortNodes(ALL, 'name').map((n) => n.name)).toEqual([
      'Attic Room',
      'Creek Gauge',
      'Fern Hollow',
      'Ridge Relay',
    ]);
    expect(sortNodes(ALL, 'snr').map((n) => n.name)).toEqual([
      'Ridge Relay',
      'Creek Gauge',
      'Fern Hollow',
      'Attic Room',
    ]);
    expect(sortNodes(ALL, 'hops').map((n) => n.name)).toEqual([
      'Ridge Relay',
      'Creek Gauge',
      'Fern Hollow',
      'Attic Room',
    ]);
    const here = { lat: 40.4, lon: -99.8 };
    expect(
      sortNodes(ALL, 'distance', here)
        .map((n) => n.name)
        .slice(0, 2)
    ).toEqual(['Ridge Relay', 'Fern Hollow']);
    // No place for us: every distance is blank, so the tie order (last heard) holds.
    expect(sortNodes(ALL, 'distance', null)[0].name).toBe('Ridge Relay');
  });

  it('sorts by traffic carried, merged by key, non-carriers last', () => {
    const relays = relayCounts([
      { public_key: ridge.public_key!.toUpperCase(), carried: 5 },
      { public_key: attic.public_key!, carried: 9 },
      { public_key: ridge.public_key!, carried: 7 },
    ]);
    expect(relays.get(ridge.public_key!.toLowerCase())).toBe(12);
    const sorted = sortNodes(ALL, 'traffic', null, relays).map((n) => n.name);
    expect(sorted.slice(0, 2)).toEqual(['Ridge Relay', 'Attic Room']);
    expect(sortNodes(ALL, 'traffic', null, null)).toHaveLength(4);
    expect(NODE_SORTS.find((s) => s.id === 'traffic')?.label).toBe('Carries most traffic');
    expect(relaysText(1)).toBe('1 relay');
    expect(relaysText(1200)).toBe('1,200 relays');
    expect(relaysText(null)).toBe('—');
  });

  it('merges map neighbors heard both ways into one marker', () => {
    const a = 'AB'.repeat(32);
    const merged = mergeNeighbors([
      { public_key: a, name: null, lat: 1, lon: 2, snr: 3 },
      { public_key: a.toLowerCase(), name: 'Ridge Relay', lat: 1, lon: 2, snr: 7 },
      { public_key: 'cd'.repeat(32), name: 'No place', lat: null, lon: null, snr: 1 },
      { public_key: 'ef'.repeat(32), name: 'No reading', lat: 1, lon: 1, snr: null },
    ]);
    expect(merged).toEqual([
      {
        lat: 1,
        lon: 2,
        name: 'Ridge Relay',
        pubkey_prefix: 'ab'.repeat(6),
        public_key: 'ab'.repeat(32),
        snr: 7,
      },
    ]);
  });

  it('calls week-old nodes quiet', () => {
    expect(NODE_FILTERS.find((f) => f.id === 'stale')?.label).toBe('Quiet · 7d');
  });

  it('does not change the input array', () => {
    const copy = [...ALL];
    sortNodes(ALL, 'name');
    expect(ALL).toEqual(copy);
  });

  it('filters by type, favorites, stale and search text', () => {
    const favs = favoriteSet([
      { public_key: '22'.repeat(32).toUpperCase(), favorite: true, note: '', updated_at: 1 },
      { public_key: '11'.repeat(32), favorite: false, note: 'just a note', updated_at: 1 },
    ]);
    expect(filterNodeList(ALL, '', 'repeaters', favs, NOW).map((n) => n.name)).toEqual([
      'Ridge Relay',
    ]);
    expect(filterNodeList(ALL, '', 'favorites', favs, NOW).map((n) => n.name)).toEqual([
      'Fern Hollow',
    ]);
    expect(filterNodeList(ALL, '', 'stale', favs, NOW).map((n) => n.name)).toEqual([
      'Attic Room',
      'Creek Gauge',
    ]);
    expect(filterNodeList(ALL, ' ridge ', 'all', favs, NOW)).toEqual([ridge]);
    expect(filterNodeList(ALL, '3333', 'all', favs, NOW)).toEqual([attic]);
    expect(filterNodeList(ALL, '', 'nonsense', favs, NOW)).toHaveLength(4);
  });

  it('counts each filter for the current search', () => {
    const counts = filterCounts(ALL, '', favoriteSet([]), NOW);
    expect(counts).toMatchObject({
      all: 4,
      favorites: 0,
      repeaters: 1,
      clients: 1,
      rooms: 1,
      sensors: 1,
      stale: 2,
    });
    expect(filterCounts(ALL, 'fern', favoriteSet([]), NOW)).toMatchObject({
      all: 1,
      clients: 1,
      repeaters: 0,
    });
  });

  it('measures distance only when both places are known', () => {
    expect(distanceKm({ lat: 1, lon: 0 }, { lat: 1, lon: 1 })).toBeCloseTo(111.2, 0);
    // 0,0 means "no position" on MeshCore.
    expect(distanceKm({ lat: 0, lon: 0 }, ridge)).toBeNull();
    expect(distanceKm(null, ridge)).toBeNull();
    expect(distanceKm({ lat: 1, lon: 0 }, attic)).toBeNull();
  });

  it('marks nodes stale after a week', () => {
    expect(isStale(NOW - 60, NOW)).toBe(false);
    expect(isStale(NOW - STALE_AFTER_SECONDS - 1, NOW)).toBe(true);
    expect(isStale(null, NOW)).toBe(true);
  });

  it('turns signal and hops into plain words', () => {
    expect([
      signalBars(8),
      signalBars(2),
      signalBars(-5),
      signalBars(-12),
      signalBars(null),
    ]).toEqual([4, 3, 2, 1, 0]);
    expect([hopsText(0), hopsText(1), hopsText(3), hopsText(null)]).toEqual([
      'Direct',
      '1 hop',
      '3 hops',
      '—',
    ]);
  });
});
