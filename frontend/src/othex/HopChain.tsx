import { useId, useState } from 'react';
import { ArrowRight, Radio } from 'lucide-react';

import { cn } from '@/lib/utils';
import { fmt, QUALITY_COLORS, shortKey, snrQuality } from './format';
import type { HeardPath, NodeSummary } from './networkApi';

/**
 * Othex: one route picture, start -> repeaters -> end, shared by the hop
 * panel, trace results and find-path results.
 *
 * Each node is a 44 px chip (a button when it has a key and `onOpenNode` is
 * given). The leg into a node shows its SNR on the arrow before it. A hop
 * whose prefix matched more than one repeater gets a "?" chip that opens the
 * other candidates under the chain (one list open at a time).
 */

export interface HopChainCandidate {
  publicKey: string | null;
  name: string;
  /** One short line, e.g. "8 km from the previous hop" or "ruled out: too far". */
  detail?: string | null;
  ruledOut?: boolean;
}

export interface HopChainNode {
  /** Stable React key; defaults to the index. */
  id?: string;
  publicKey?: string | null;
  /** Display name (falls back to the short key, then the prefix). */
  name?: string | null;
  /** Hop prefix in hex, shown small next to the name. */
  prefix?: string | null;
  /** 'start' and 'end' get a radio glyph; hops are plain chips. */
  role?: 'start' | 'hop' | 'end';
  /** SNR (dB) of the leg arriving at this node, drawn on the arrow before it. */
  snr?: number | null;
  rssi?: number | null;
  /** The prefix matched several repeaters; `candidates` lists the others. */
  ambiguous?: boolean;
  /** No repeater could be matched (shown muted). */
  unknown?: boolean;
  candidates?: HopChainCandidate[];
}

export interface HopChainProps {
  nodes: HopChainNode[];
  /** Accessible name of the list, e.g. "Route from Fern Hollow". */
  label?: string;
  /** Tap on a node with a key. Without it, chips are plain text. */
  onOpenNode?: (publicKey: string) => void;
  className?: string;
}

/** Shared look for a 44 px hop/route pill (also usable for hop-count badges). */
export const HOP_PILL_CLASS =
  'inline-flex min-h-11 items-center gap-1.5 rounded-full bg-surface-2 px-3 text-sm text-foreground';

export function nodeLabel(node: HopChainNode): string {
  if (node.name) return node.name;
  if (node.publicKey) return shortKey(node.publicKey);
  if (node.prefix) return node.prefix.toUpperCase();
  return 'Unknown';
}

export function HopChain({ nodes, label = 'Route', onOpenNode, className }: HopChainProps) {
  const [openIndex, setOpenIndex] = useState<number | null>(null);
  const listId = useId();
  if (nodes.length === 0) return null;
  const open = openIndex != null ? nodes[openIndex] : null;
  return (
    <div className={cn('space-y-2', className)} data-testid="othex-hop-chain">
      <ol aria-label={label} className="flex flex-wrap items-center gap-x-1 gap-y-2">
        {nodes.map((node, i) => {
          const name = nodeLabel(node);
          const quality = snrQuality(node.snr ?? null);
          const others = node.candidates ?? [];
          const clickable = Boolean(node.publicKey && onOpenNode && !node.unknown);
          const chipClass = cn(
            HOP_PILL_CLASS,
            'max-w-full',
            node.unknown && 'text-muted-foreground',
            clickable &&
              'hover:bg-surface-3 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring'
          );
          const glyph =
            node.role === 'start' || node.role === 'end' ? (
              <Radio className="h-3.5 w-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
            ) : null;
          const prefix =
            node.prefix && node.role !== 'start' && node.role !== 'end' ? (
              <span aria-hidden="true" className="font-mono text-xs text-faint">
                {node.prefix.toUpperCase()}
              </span>
            ) : null;
          return (
            <li
              key={node.id ?? i}
              className="flex max-w-full items-center gap-1"
              data-hop-index={i}
            >
              {i > 0 && (
                <span className="inline-flex items-center gap-0.5 px-0.5 text-xs text-muted-foreground">
                  {node.snr != null && (
                    <span style={{ color: QUALITY_COLORS[quality] }}>
                      <span className="sr-only">SNR </span>
                      {fmt(node.snr, 'dB', 1)}
                    </span>
                  )}
                  <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
                  <span className="sr-only">to</span>
                </span>
              )}
              {clickable ? (
                <button
                  type="button"
                  className={chipClass}
                  onClick={() => onOpenNode!(node.publicKey!)}
                >
                  {glyph}
                  {prefix}
                  <span className="truncate">{name}</span>
                </button>
              ) : (
                <span className={chipClass}>
                  {glyph}
                  {prefix}
                  <span className="truncate">{name}</span>
                </span>
              )}
              {node.ambiguous && others.length > 0 && (
                <button
                  type="button"
                  className={cn(
                    'inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-full text-sm',
                    openIndex === i
                      ? 'bg-primary text-primary-foreground'
                      : 'bg-surface-2 text-muted-foreground hover:bg-surface-3'
                  )}
                  aria-expanded={openIndex === i}
                  aria-controls={listId}
                  aria-label={`Not sure: ${others.length} other match${others.length === 1 ? '' : 'es'} for ${name}`}
                  title="Other possible repeaters"
                  onClick={() => setOpenIndex((v) => (v === i ? null : i))}
                >
                  ?
                </button>
              )}
            </li>
          );
        })}
      </ol>
      {open && (
        <div
          id={listId}
          className="rounded-othex bg-surface-2 px-3 py-2 text-xs text-muted-foreground"
        >
          <p className="text-foreground/80">
            {nodeLabel(open)} is a best guess for{' '}
            {open.prefix ? open.prefix.toUpperCase() : 'this hop'}. Other matches:
          </p>
          <ul className="mt-1 space-y-1">
            {(open.candidates ?? []).map((c, idx) => (
              <li
                key={`${c.publicKey ?? 'none'}-${idx}`}
                className={c.ruledOut ? 'text-faint' : undefined}
              >
                {c.publicKey && onOpenNode ? (
                  <button
                    type="button"
                    className="min-h-11 text-left text-primary underline-offset-2 hover:underline"
                    onClick={() => onOpenNode(c.publicKey!)}
                  >
                    {c.name}
                  </button>
                ) : (
                  <span>{c.name}</span>
                )}
                {c.detail ? <> · {c.detail}</> : null}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

/** True when a hop's reading is just our radio's reading copied onto it. */
export function isReceiverReading(
  hop: { snr: number | null; rssi: number | null },
  path: { snr: number | null; rssi: number | null }
): boolean {
  return (hop.snr != null || hop.rssi != null) && hop.snr === path.snr && hop.rssi === path.rssi;
}

/** Build a chain for one heard path: sender, resolved hops, our receiving radio. */
export function hopChainFromPath(
  path: HeardPath,
  sender: NodeSummary,
  receiver: NodeSummary,
  formatKm: (km: number) => string = (km) => `${km.toFixed(1)} km`
): HopChainNode[] {
  const nodes: HopChainNode[] = [
    {
      id: 'start',
      role: 'start',
      publicKey: sender.public_key,
      name: sender.name ?? (sender.public_key ? shortKey(sender.public_key) : 'Unknown sender'),
    },
  ];
  const lastIndex = path.hops.length - 1;
  path.hops.forEach((hop, i) => {
    const others = hop.candidates.filter((c) => c.public_key !== hop.public_key);
    // The server copies our radio's reading onto the last hop; it measures
    // the leg into our radio, so draw it once, on that arrow.
    const copied = i === lastIndex && isReceiverReading(hop, path);
    nodes.push({
      id: `hop-${hop.index}`,
      role: 'hop',
      publicKey: hop.public_key,
      prefix: hop.prefix,
      name: hop.public_key
        ? (hop.name ?? shortKey(hop.public_key))
        : hop.candidates.length === 0
          ? 'Unknown repeater'
          : 'No plausible repeater',
      unknown: !hop.public_key,
      snr: copied ? null : hop.snr,
      rssi: copied ? null : hop.rssi,
      ambiguous: others.length > 0,
      candidates: others.map((c) => ({
        publicKey: c.public_key,
        name: c.name ?? (c.public_key ? shortKey(c.public_key) : 'Unknown'),
        ruledOut: c.rejected,
        detail:
          c.rejected && c.reason
            ? `ruled out: ${c.reason}`
            : c.distance_prev_km != null
              ? `${formatKm(c.distance_prev_km)} from the previous hop`
              : null,
      })),
    });
  });
  nodes.push({
    id: 'end',
    role: 'end',
    publicKey: receiver.public_key,
    name: receiver.name ?? 'This radio',
    snr: path.snr,
    rssi: path.rssi,
  });
  return nodes;
}

export type RouteTag = 'Shortest' | 'Strongest' | 'Latest';

/**
 * Pick the routes to lead with: shortest (fewest hops), strongest (best
 * SNR into our radio) and latest. One entry per route, tags merged, in the
 * order shortest, strongest, latest; the rest are "other routes".
 */
export function pickRouteHighlights(paths: HeardPath[]): { index: number; tags: RouteTag[] }[] {
  if (paths.length === 0) return [];
  const tags = new Map<number, RouteTag[]>();
  const add = (index: number, tag: RouteTag) => {
    const list = tags.get(index) ?? [];
    list.push(tag);
    tags.set(index, list);
  };
  const by = (
    score: (p: HeardPath) => number | null,
    better: (a: number, b: number) => boolean
  ) => {
    let best: number | null = null;
    let bestScore: number | null = null;
    paths.forEach((p, i) => {
      const s = score(p);
      if (s == null) return;
      if (
        bestScore == null ||
        better(s, bestScore) ||
        (s === bestScore && (p.last_heard ?? 0) > (paths[best!].last_heard ?? 0))
      ) {
        best = i;
        bestScore = s;
      }
    });
    return best;
  };
  const shortest = by(
    (p) => p.hops.length,
    (a, b) => a < b
  );
  const strongest = by(
    (p) => p.best_snr ?? p.snr,
    (a, b) => a > b
  );
  const latest = by(
    (p) => p.last_heard,
    (a, b) => a > b
  );
  if (shortest != null) add(shortest, 'Shortest');
  if (strongest != null) add(strongest, 'Strongest');
  if (latest != null) add(latest, 'Latest');
  return [...tags.entries()].map(([index, t]) => ({ index, tags: t }));
}

export default HopChain;
