import type { Contact } from '../../types';
import { findContactsByPrefix, parsePathHops } from '../../utils/pathUtils';
import { shortKey } from '../format';
import type { HopChainNode } from '../HopChain';

export interface RouteEnd {
  name: string;
  publicKey: string | null;
}

/**
 * Pure: a HopChain for a stored route (hex path, hop count), resolving each
 * hop prefix against the known repeaters. A negative hop count means flood
 * (no stored route): the chain is then just the two ends.
 */
export function routeChain(
  route: { path: string | null; path_len: number } | null,
  from: RouteEnd,
  to: RouteEnd,
  contacts: Contact[],
  endSnr: number | null = null
): HopChainNode[] {
  const nodes: HopChainNode[] = [
    { id: 'start', role: 'start', publicKey: from.publicKey, name: from.name },
  ];
  const hops = route && route.path_len > 0 ? parsePathHops(route.path, route.path_len) : [];
  hops.forEach((prefix, i) => {
    const matches = findContactsByPrefix(prefix, contacts, true);
    const first = matches[0] ?? null;
    nodes.push({
      id: `hop-${i}`,
      role: 'hop',
      prefix,
      publicKey: matches.length === 1 ? first.public_key : null,
      name:
        matches.length === 1
          ? (first.name ?? shortKey(first.public_key))
          : matches.length === 0
            ? 'Unknown repeater'
            : `${matches.length} repeaters match`,
      unknown: matches.length === 0,
      ambiguous: matches.length > 1,
      candidates:
        matches.length > 1
          ? matches.map((c) => ({
              publicKey: c.public_key,
              name: c.name ?? shortKey(c.public_key),
            }))
          : undefined,
    });
  });
  nodes.push({ id: 'end', role: 'end', publicKey: to.publicKey, name: to.name, snr: endSnr });
  return nodes;
}

/** "direct", "2 hops", "flood" for a stored hop count. */
export function hopsText(pathLen: number | null | undefined): string {
  if (pathLen == null || pathLen < 0) return 'flood';
  if (pathLen === 0) return 'direct';
  return `${pathLen} hop${pathLen === 1 ? '' : 's'}`;
}
