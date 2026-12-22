import { useEffect, useMemo, useRef, useState } from 'react';
import {
  forceCenter,
  forceCollide,
  forceLink,
  forceManyBody,
  forceSimulation,
  type SimulationLinkDatum,
  type SimulationNodeDatum,
} from 'd3-force';

import { openMapFocus } from './nav';
import { openNodePage } from './navStore';
import type { NetworkGraph } from './networkApi';
import { QUALITY_COLORS } from './format';
import { cn } from '@/lib/utils';

interface SimNode extends SimulationNodeDatum {
  id: string;
  name: string;
  type: number | null;
  isSelf: boolean;
  degree: number;
  /** Has a position, so it can be shown on the map. */
  located: boolean;
}

interface SimLink extends SimulationLinkDatum<SimNode> {
  count: number;
  snr: number | null;
  color: string;
  dashed: boolean;
}

const MAX_NODES = 120;

/** Deterministic force layout (fixed tick count, seeded start positions). */
export function layoutGraph(graph: NetworkGraph) {
  const degree = new Map<string, number>();
  for (const e of graph.edges) {
    degree.set(e.source, (degree.get(e.source) ?? 0) + e.count);
    degree.set(e.target, (degree.get(e.target) ?? 0) + e.count);
  }
  const keep = new Set(
    graph.nodes
      .map((n) => n.public_key ?? '')
      .filter(Boolean)
      .sort((a, b) => (degree.get(b) ?? 0) - (degree.get(a) ?? 0))
      .slice(0, MAX_NODES)
  );
  if (graph.self_key) keep.add(graph.self_key);

  const nodes: SimNode[] = graph.nodes
    .filter((n) => n.public_key && keep.has(n.public_key))
    .map((n, i) => {
      const angle = (i / Math.max(1, graph.nodes.length)) * Math.PI * 2;
      const isSelf = n.is_self || n.public_key === graph.self_key;
      return {
        id: n.public_key!,
        name: n.name ?? n.public_key!.slice(0, 8),
        type: n.type,
        isSelf,
        degree: degree.get(n.public_key!) ?? 0,
        located: n.lat != null && n.lon != null && !(n.lat === 0 && n.lon === 0),
        x: isSelf ? 0 : Math.cos(angle) * 120,
        y: isSelf ? 0 : Math.sin(angle) * 120,
        fx: isSelf ? 0 : undefined,
        fy: isSelf ? 0 : undefined,
      };
    });
  const ids = new Set(nodes.map((n) => n.id));

  // One line per pair; keep the best-known signal reading.
  const pairs = new Map<string, SimLink>();
  for (const e of graph.edges) {
    if (!ids.has(e.source) || !ids.has(e.target)) continue;
    const key = e.source < e.target ? `${e.source}|${e.target}` : `${e.target}|${e.source}`;
    const existing = pairs.get(key);
    if (existing) {
      existing.count += e.count;
      if (e.snr != null && (existing.snr == null || e.snr > existing.snr)) existing.snr = e.snr;
      if (e.quality !== 'unknown') {
        existing.color = QUALITY_COLORS[e.quality];
        existing.dashed = false;
      }
      continue;
    }
    pairs.set(key, {
      source: e.source,
      target: e.target,
      count: e.count,
      snr: e.snr,
      color: QUALITY_COLORS[e.quality],
      dashed: e.quality === 'unknown',
    });
  }
  const links = [...pairs.values()];

  const sim = forceSimulation<SimNode>(nodes)
    .force(
      'link',
      forceLink<SimNode, SimLink>(links)
        .id((d) => d.id)
        .distance(70)
        .strength(0.6)
    )
    .force('charge', forceManyBody().strength(-160))
    .force('center', forceCenter(0, 0))
    .force('collide', forceCollide(18))
    .stop();
  for (let i = 0; i < 300; i++) sim.tick();

  const xs = nodes.map((n) => n.x ?? 0);
  const ys = nodes.map((n) => n.y ?? 0);
  const pad = 60;
  const minX = Math.min(0, ...xs) - pad;
  const minY = Math.min(0, ...ys) - pad;
  const width = Math.max(...xs, 0) - minX + pad;
  const height = Math.max(...ys, 0) - minY + pad;
  return { nodes, links, viewBox: `${minX} ${minY} ${width} ${height}` };
}

export interface HearsEntry {
  id: string;
  name: string;
  isSelf: boolean;
  links: { id: string; name: string; count: number; snr: number | null }[];
}

/** The same graph as plain rows: each node with the nodes it shares a link with. */
export function hearsList(graph: NetworkGraph): HearsEntry[] {
  const names = new Map(
    graph.nodes
      .filter((n) => n.public_key)
      .map((n) => [n.public_key!, n.name ?? n.public_key!.slice(0, 8)])
  );
  const rows = new Map<string, Map<string, { count: number; snr: number | null }>>();
  const add = (a: string, b: string, count: number, snr: number | null) => {
    const row = rows.get(a) ?? new Map<string, { count: number; snr: number | null }>();
    const cur = row.get(b);
    row.set(b, {
      count: (cur?.count ?? 0) + count,
      snr: cur?.snr != null && (snr == null || cur.snr > snr) ? cur.snr : snr,
    });
    rows.set(a, row);
  };
  for (const e of graph.edges) {
    if (e.source === e.target) continue;
    add(e.source, e.target, e.count, e.snr);
    add(e.target, e.source, e.count, e.snr);
  }
  const total = (m: Map<string, { count: number }>) =>
    [...m.values()].reduce((s, v) => s + v.count, 0);
  return [...rows.entries()]
    .map(([id, row]) => ({
      id,
      name: names.get(id) ?? id.slice(0, 8),
      isSelf: id === graph.self_key,
      links: [...row.entries()]
        .map(([other, v]) => ({ id: other, name: names.get(other) ?? other.slice(0, 8), ...v }))
        .sort((a, b) => b.count - a.count || a.name.localeCompare(b.name)),
      _total: total(row),
    }))
    .sort(
      (a, b) =>
        Number(b.isSelf) - Number(a.isSelf) || b._total - a._total || a.name.localeCompare(b.name)
    )
    .map(({ _total: _unused, ...rest }) => rest);
}

const LEGEND_QUALITY: { key: keyof typeof QUALITY_COLORS; label: string }[] = [
  { key: 'good', label: 'Strong signal' },
  { key: 'fair', label: 'Fair' },
  { key: 'poor', label: 'Weak' },
];

function GraphLegend() {
  return (
    <ul
      className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground"
      aria-label="Legend"
    >
      {LEGEND_QUALITY.map((q) => (
        <li key={q.key} className="inline-flex items-center gap-1.5">
          <svg width="22" height="8" aria-hidden="true">
            <line x1="1" y1="4" x2="21" y2="4" stroke={QUALITY_COLORS[q.key]} strokeWidth="3" />
          </svg>
          {q.label}
        </li>
      ))}
      <li className="inline-flex items-center gap-1.5">
        <svg width="22" height="8" aria-hidden="true">
          <line
            x1="1"
            y1="4"
            x2="21"
            y2="4"
            stroke={QUALITY_COLORS.unknown}
            strokeWidth="2"
            strokeDasharray="4 4"
          />
        </svg>
        No signal reading
      </li>
      <li>Thicker line = heard more often</li>
      <li className="inline-flex items-center gap-1.5">
        <svg width="12" height="12" aria-hidden="true">
          <circle cx="6" cy="6" r="5" fill="#8ccbd3" />
        </svg>
        This radio
      </li>
      <li className="inline-flex items-center gap-1.5">
        <svg width="12" height="12" aria-hidden="true">
          <circle cx="6" cy="6" r="4.5" fill="#5f8f96" />
        </svg>
        Repeater
      </li>
      <li className="inline-flex items-center gap-1.5">
        <svg width="12" height="12" aria-hidden="true">
          <circle cx="6" cy="6" r="3.5" fill="#6b6b72" />
        </svg>
        Other node
      </li>
    </ul>
  );
}

function HearsListView({ graph }: { graph: NetworkGraph }) {
  const rows = useMemo(() => hearsList(graph), [graph]);
  return (
    <ul className="space-y-2" aria-label="Who hears whom, as a list" data-testid="othex-hears-list">
      {rows.map((r) => (
        <li key={r.id} className="rounded-othex bg-surface-1 px-3 py-2">
          <button
            type="button"
            className="min-h-11 text-left text-primary underline-offset-2 hover:underline"
            onClick={() => openNodePage(r.id, 'network')}
          >
            {r.name}
            {r.isSelf ? ' (this radio)' : ''}
          </button>
          <p className="text-sm text-muted-foreground">
            {r.links.length} link{r.links.length === 1 ? '' : 's'}:{' '}
            {r.links
              .map(
                (l) =>
                  `${l.name} (${l.count}×${l.snr != null ? `, SNR ${l.snr.toFixed(1)} dB` : ''})`
              )
              .join(', ')}
          </p>
        </li>
      ))}
    </ul>
  );
}

/** Pixels the SVG is drawn at, so labels stay readable whatever the layout size. */
function useSize(ref: React.RefObject<Element | null>, fallback = { w: 600, h: 480 }) {
  const [size, setSize] = useState(fallback);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const read = () => {
      const r = el.getBoundingClientRect();
      if (r.width > 0 && r.height > 0) {
        setSize((cur) =>
          cur.w === r.width && cur.h === r.height ? cur : { w: r.width, h: r.height }
        );
      }
    };
    read();
    if (typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver(read);
    ro.observe(el);
    return () => ro.disconnect();
  }, [ref]);
  return size;
}

/**
 * Who hears whom, drawn calmly: line width = how often, color = signal.
 * Tap a node to light up its links; the list view carries the same data.
 */
export function HearsGraph({ graph }: { graph: NetworkGraph }) {
  const layout = useMemo(() => layoutGraph(graph), [graph]);
  const [view, setView] = useState<'graph' | 'list'>('graph');
  const [selected, setSelected] = useState<string | null>(null);
  const boxRef = useRef<HTMLDivElement>(null);
  const px = useSize(boxRef);

  useEffect(() => setSelected(null), [graph]);

  if (layout.nodes.length === 0) {
    return (
      <p className="text-muted-foreground">
        Nothing heard yet in this window. Links appear as adverts and messages arrive.
      </p>
    );
  }

  const [, , vbW, vbH] = layout.viewBox.split(' ').map(Number);
  // viewBox units per screen pixel. The SVG keeps its aspect inside a height
  // clamped to the space (about 220-480px), so the tighter side rules.
  const unit = Math.max(0.5, (vbW || 600) / Math.max(1, px.w), (vbH || 480) / Math.max(1, px.h));
  const font = 13 * unit;
  const neighbors = new Set<string>();
  if (selected) {
    neighbors.add(selected);
    for (const l of layout.links) {
      const s = (l.source as SimNode).id;
      const t = (l.target as SimNode).id;
      if (s === selected) neighbors.add(t);
      if (t === selected) neighbors.add(s);
    }
  }
  const sel = selected ? layout.nodes.find((n) => n.id === selected) : null;
  const selLinks = selected
    ? layout.links.filter(
        (l) => (l.source as SimNode).id === selected || (l.target as SimNode).id === selected
      )
    : [];

  const pick = (id: string) => setSelected((cur) => (cur === id ? null : id));

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap gap-2" role="group" aria-label="View">
        {(['graph', 'list'] as const).map((v) => (
          <button
            key={v}
            type="button"
            aria-pressed={view === v}
            onClick={() => setView(v)}
            className={cn(
              'min-h-11 rounded-full px-4 text-sm',
              view === v
                ? 'bg-primary text-primary-foreground'
                : 'bg-surface-2 text-muted-foreground hover:bg-surface-3'
            )}
          >
            {v === 'graph' ? 'Picture' : 'List'}
          </button>
        ))}
      </div>

      {view === 'list' ? (
        <HearsListView graph={graph} />
      ) : (
        <>
          <div ref={boxRef} className="w-full">
            <svg
              viewBox={layout.viewBox}
              className="h-[clamp(220px,55vh,480px)] w-full touch-manipulation"
              role="group"
              aria-label={`Who hears whom: ${layout.nodes.length} nodes, ${layout.links.length} links. Tap a node to light up its links.`}
              data-testid="othex-hears-graph"
              onClick={(e) => {
                if (e.target === e.currentTarget) setSelected(null);
              }}
              onKeyDown={(e) => {
                if (e.key === 'Escape') setSelected(null);
              }}
            >
              {layout.links.map((l, i) => {
                const s = l.source as SimNode;
                const t = l.target as SimNode;
                const lit = !selected || s.id === selected || t.id === selected;
                return (
                  <line
                    key={i}
                    x1={s.x}
                    y1={s.y}
                    x2={t.x}
                    y2={t.y}
                    stroke={l.color}
                    strokeOpacity={lit ? (l.dashed ? 0.5 : 0.85) : 0.1}
                    strokeWidth={
                      Math.min(6, 1 + Math.log2(1 + l.count) * 0.7) *
                      unit *
                      (selected && lit ? 1.4 : 1)
                    }
                    strokeDasharray={l.dashed ? `${4 * unit} ${5 * unit}` : undefined}
                    data-lit={selected ? String(lit) : undefined}
                  />
                );
              })}
              {layout.nodes.map((n) => {
                const lit = !selected || neighbors.has(n.id);
                const r = (n.isSelf ? 9 : n.type === 2 ? 7 : 5) * unit;
                return (
                  <g
                    key={n.id}
                    transform={`translate(${n.x ?? 0},${n.y ?? 0})`}
                    className="cursor-pointer focus:outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-primary"
                    role="button"
                    tabIndex={0}
                    aria-pressed={selected === n.id}
                    aria-label={`${n.name}${n.isSelf ? ' (this radio)' : ''}`}
                    opacity={lit ? 1 : 0.3}
                    onClick={() => pick(n.id)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault();
                        pick(n.id);
                      }
                    }}
                  >
                    {/* Invisible 44 px tap area. */}
                    <circle r={22 * unit} fill="transparent" />
                    <circle
                      r={selected === n.id ? r * 1.35 : r}
                      fill={n.isSelf ? '#8ccbd3' : n.type === 2 ? '#5f8f96' : '#6b6b72'}
                    />
                    <text
                      y={-(r + 5 * unit)}
                      textAnchor="middle"
                      fontSize={font}
                      fill={n.isSelf || selected === n.id ? '#8ccbd3' : '#a3a3a9'}
                      paintOrder="stroke"
                      stroke="hsl(var(--background))"
                      strokeWidth={3 * unit}
                      strokeLinejoin="round"
                    >
                      {n.name.length > 18 ? `${n.name.slice(0, 17)}…` : n.name}
                    </text>
                  </g>
                );
              })}
            </svg>
          </div>
          {sel ? (
            <div
              className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-othex bg-surface-1 px-3 py-2 text-sm text-muted-foreground"
              role="status"
              data-testid="othex-hears-selected"
            >
              <span className="text-foreground">{sel.name}</span>
              <span>
                {selLinks.length} link{selLinks.length === 1 ? '' : 's'} ·{' '}
                {selLinks.reduce((s, l) => s + l.count, 0)}× heard
              </span>
              <button
                type="button"
                className="min-h-11 rounded-full bg-primary px-4 text-primary-foreground"
                onClick={() => openNodePage(sel.id, 'network')}
              >
                Open node
              </button>
              {sel.located && (
                <button
                  type="button"
                  className="min-h-11 rounded-full bg-surface-2 px-4 text-foreground hover:bg-surface-3"
                  onClick={() => openMapFocus(sel.id)}
                >
                  Show on map
                </button>
              )}
              <button
                type="button"
                className="min-h-11 rounded-full bg-surface-2 px-4"
                onClick={() => setSelected(null)}
              >
                Clear
              </button>
            </div>
          ) : (
            <p className="text-xs text-muted-foreground">Tap a node to light up its links.</p>
          )}
          <GraphLegend />
        </>
      )}
    </div>
  );
}

export default HearsGraph;
