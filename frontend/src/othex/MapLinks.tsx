import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react';
import { Marker, Polyline, Tooltip, useMap, useMapEvents } from 'react-leaflet';
import L from 'leaflet';
import { X } from 'lucide-react';

import { cn } from '@/lib/utils';
import { openNodePage } from './nav';
import { othexApi, useOthexData, type NetworkGraph } from './networkApi';
import {
  QUALITY_COLORS,
  QUALITY_LABELS,
  shortKey,
  snrQuality,
  timeAgo,
  type SnrQuality,
} from './format';

const STORAGE_KEY = 'othex-map-links';
const REFRESH_MS = 60_000;
/** Leaflet pane for the links: under the node markers so lines never steal a marker tap. */
const LINKS_PANE = 'othexLinks';

/** Quiet mode keeps this many of the busiest links (plus signal and selection). */
export const QUIET_TOP_N = 40;
/** Largest window the graph endpoint accepts (90 days). */
export const MAX_GRAPH_HOURS = 90 * 24;

export type MapLinkMode = 'off' | 'quiet' | 'all';

const MODE_LABELS: Record<MapLinkMode, string> = { off: 'Off', quiet: 'Quiet', all: 'All links' };

/** One end of a link as the map shows it (a visible marker). */
export interface MapLinkEnd {
  position: [number, number];
  name?: string | null;
}

export interface MapLink {
  /** Stable id: both public keys (lowercase, sorted) joined with "|". */
  key: string;
  /** Lower of the two keys. */
  a: string;
  /** Higher of the two keys. */
  b: string;
  aName: string;
  bName: string;
  positions: [[number, number], [number, number]];
  /** Heard count, both directions. */
  count: number;
  /** Times b heard a (edges a -> b). */
  aToB: number;
  /** Times a heard b (edges b -> a). */
  bToA: number;
  /** Best SNR reading on this link, if any. */
  snr: number | null;
  quality: SnrQuality;
  lastHeard: number | null;
}

function compareKeys(x: string, y: string): number {
  return x < y ? -1 : x > y ? 1 : 0;
}

/** Stable draw order: quiet links first, busiest last (on top); ties by key. */
function compareLinks(x: MapLink, y: MapLink): number {
  return x.count - y.count || compareKeys(x.key, y.key);
}

/**
 * Fold directed who-hears-whom edges (a -> b means b heard a) into one map
 * line per node pair. With `visible`, only pairs whose both ends are visible
 * markers are kept, drawn at the markers' positions; without it, the graph's
 * own node positions are used.
 */
export function buildMapLinks(
  graph: NetworkGraph | null,
  visible: ReadonlyMap<string, MapLinkEnd> | null = null
): MapLink[] {
  if (!graph) return [];
  const nodes = new Map(graph.nodes.map((n) => [(n.public_key ?? '').toLowerCase(), n]));
  const where = (key: string): [number, number] | null => {
    if (visible) return visible.get(key)?.position ?? null;
    const n = nodes.get(key);
    return n && n.lat != null && n.lon != null ? [n.lat, n.lon] : null;
  };
  const nameOf = (key: string) => nodes.get(key)?.name || visible?.get(key)?.name || shortKey(key);
  const links = new Map<string, MapLink>();
  for (const e of graph.edges) {
    const source = e.source.toLowerCase();
    const target = e.target.toLowerCase();
    if (source === target) continue;
    const ps = where(source);
    const pt = where(target);
    if (!ps || !pt) continue;
    const forward = source < target;
    const [a, b] = forward ? [source, target] : [target, source];
    const key = `${a}|${b}`;
    let link = links.get(key);
    if (!link) {
      link = {
        key,
        a,
        b,
        aName: nameOf(a),
        bName: nameOf(b),
        positions: forward ? [ps, pt] : [pt, ps],
        count: 0,
        aToB: 0,
        bToA: 0,
        snr: null,
        quality: 'unknown',
        lastHeard: null,
      };
      links.set(key, link);
    }
    link.count += e.count;
    if (forward) link.aToB += e.count;
    else link.bToA += e.count;
    if (e.snr != null && (link.snr == null || e.snr > link.snr)) {
      link.snr = e.snr;
      link.quality = e.quality && e.quality !== 'unknown' ? e.quality : snrQuality(e.snr);
    }
    if (e.last_heard != null && (link.lastHeard == null || e.last_heard > link.lastHeard)) {
      link.lastHeard = e.last_heard;
    }
  }
  return [...links.values()].sort(compareLinks);
}

export interface SelectMapLinksOptions {
  mode: MapLinkMode;
  /** The selected node: its links are always kept. */
  selectedKey?: string | null;
  topN?: number;
}

/**
 * Which links the map draws. Quiet: every link with an SNR reading, the `topN`
 * busiest, and all of the selected node's links. All: every link. Off: none.
 * Duplicate keys are dropped; the result is in a stable draw order.
 */
export function selectMapLinks(
  links: readonly MapLink[],
  { mode, selectedKey = null, topN = QUIET_TOP_N }: SelectMapLinksOptions
): MapLink[] {
  if (mode === 'off') return [];
  const seen = new Set<string>();
  const unique: MapLink[] = [];
  for (const link of links) {
    if (seen.has(link.key)) continue;
    seen.add(link.key);
    unique.push(link);
  }
  if (mode === 'all') return unique.sort(compareLinks);
  const selected = selectedKey ? selectedKey.toLowerCase() : null;
  const busiest = new Set(
    [...unique]
      .sort((x, y) => y.count - x.count || compareKeys(x.key, y.key))
      .slice(0, Math.max(0, topN))
      .map((l) => l.key)
  );
  return unique
    .filter(
      (l) =>
        l.snr != null ||
        busiest.has(l.key) ||
        (selected != null && (l.a === selected || l.b === selected))
    )
    .sort(compareLinks);
}

/**
 * Graph window in hours for the map's "Heard since" cutoff (epoch seconds;
 * null = no lower bound, so the longest window the server allows).
 */
export function hoursForWindow(cutoffSec: number | null, nowSec: number): number {
  if (cutoffSec == null) return MAX_GRAPH_HOURS;
  const hours = Math.ceil((nowSec - cutoffSec) / 3600);
  if (!Number.isFinite(hours)) return MAX_GRAPH_HOURS;
  return Math.min(MAX_GRAPH_HOURS, Math.max(1, hours));
}

/** Saved link mode. Older builds stored 'on' / 'off'. */
export function readLinkMode(): MapLinkMode {
  try {
    const stored = localStorage.getItem(STORAGE_KEY);
    if (stored === 'off' || stored === 'all') return stored;
  } catch {
    // private mode: fall through
  }
  return 'quiet';
}

function saveLinkMode(mode: MapLinkMode) {
  try {
    localStorage.setItem(STORAGE_KEY, mode);
  } catch {
    // private mode: keep it in memory only
  }
}

/** Screen angle (degrees, clockwise from east) of a -> b on the Web Mercator map. */
export function screenAngle(from: [number, number], to: [number, number]): number {
  const y = (lat: number) => Math.log(Math.tan(Math.PI / 4 + (lat * Math.PI) / 360));
  const dx = ((to[1] - from[1]) * Math.PI) / 180;
  const dy = -(y(to[0]) - y(from[0]));
  return (Math.atan2(dy, dx) * 180) / Math.PI;
}

function along(from: [number, number], to: [number, number], t: number): [number, number] {
  return [from[0] + (to[0] - from[0]) * t, from[1] + (to[1] - from[1]) * t];
}

const arrowIcons = new Map<string, L.DivIcon>();
function arrowIcon(color: string, angle: number): L.DivIcon {
  const deg = Math.round(angle);
  const id = `${color}|${deg}`;
  let icon = arrowIcons.get(id);
  if (!icon) {
    icon = L.divIcon({
      className: 'othex-map-arrow',
      html: `<svg width="16" height="16" viewBox="0 0 16 16" style="display:block;transform:rotate(${deg}deg)" aria-hidden="true"><path d="M3 2.5 L13.5 8 L3 13.5 L5.5 8 Z" fill="${color}"/></svg>`,
      iconSize: [16, 16],
      iconAnchor: [8, 8],
    });
    arrowIcons.set(id, icon);
  }
  return icon;
}

/**
 * Visible line style. Ordinary links stay at most 3 px wide and the selected
 * node's links at most 5 px; unselected and unknown links are fainter so dense
 * areas stay readable. Unknown links stay dashed.
 */
export function linkPathOptions(
  count: number,
  quality: SnrQuality,
  lit: boolean,
  anyLit: boolean
): { color: string; weight: number; opacity: number; dashArray?: string } {
  const unknown = quality === 'unknown';
  const base = Math.min(3, 1 + Math.log2(1 + count) * 0.5);
  return {
    color: QUALITY_COLORS[quality],
    weight: lit ? Math.min(5, base + 2) : base,
    opacity: lit ? 1 : anyLit ? 0.2 : unknown ? 0.35 : 0.6,
    dashArray: unknown && !lit ? '4 6' : undefined,
  };
}

const QUALITY_WORDS: Record<SnrQuality, string> = {
  good: 'good',
  fair: 'fair',
  poor: 'poor',
  unknown: 'no reading',
};

function times(n: number): string {
  return n === 1 ? 'once' : `${n} times`;
}

/** Stop taps and wheel on an overlay panel from reaching the map under it. */
function shieldFromMap(el: HTMLElement | null) {
  if (!el) return;
  L.DomEvent.disableClickPropagation(el);
  L.DomEvent.disableScrollPropagation(el);
}

/** Create the links pane once, just under the overlay (marker) pane. */
function useLinksPane(): boolean {
  const map = useMap();
  const [ready, setReady] = useState(() => Boolean(map.getPane?.(LINKS_PANE)));
  useEffect(() => {
    if (!map.getPane || !map.createPane) return;
    if (!map.getPane(LINKS_PANE)) {
      const pane = map.createPane(LINKS_PANE);
      const overlay = map.getPane('overlayPane');
      if (overlay?.parentNode) overlay.parentNode.insertBefore(pane, overlay);
      // Empty SVG areas must not swallow taps meant for the pane below (or the
      // map): only the drawn, interactive paths take pointer events.
      pane.style.pointerEvents = 'none';
      if (overlay) overlay.style.pointerEvents = 'none';
    }
    setReady(true);
  }, [map]);
  return ready;
}

type Panel = { kind: 'none' } | { kind: 'legend' } | { kind: 'link'; key: string };
const NO_PANEL: Panel = { kind: 'none' };

export interface OthexMapLinksProps {
  /** Graph window in hours (follow the map's "Heard since"). */
  hours?: number;
  /** Visible markers by lowercase public key; links need both ends here. */
  visible?: ReadonlyMap<string, MapLinkEnd> | null;
  /** Selected node: its links are always drawn, highlighted, with arrows. */
  selectedKey?: string | null;
  /** Small screens: the legend is a pill that opens a bottom sheet. */
  compact?: boolean;
  /** Extra legend rows for the small-screen sheet (marker colors). */
  markerLegend?: ReactNode;
}

/** Invisible tap corridor along each link: a 44 px target on every screen. */
export const HIT_WEIGHT = 44;

/**
 * Othex: who-hears-whom links between nodes on the core app's map, colored by SNR.
 * Rendered inside MapView's MapContainer. One overlay at a time: the legend
 * (sheet on small screens) or a link card.
 */
export function OthexMapLinks({
  hours = 7 * 24,
  visible = null,
  selectedKey = null,
  compact = false,
  markerLegend,
}: OthexMapLinksProps) {
  const [mode, setModeState] = useState<MapLinkMode>(readLinkMode);
  const [panel, setPanel] = useState<Panel>(NO_PANEL);
  const paneReady = useLinksPane();
  // Keyed on the window: a new window never shows the last window's links.
  const graph = useOthexData((signal) => othexApi.graphHours(hours, signal), [hours], REFRESH_MS, {
    key: String(hours),
    paused: mode === 'off',
  });
  const links = useMemo(() => buildMapLinks(graph.data, visible), [graph.data, visible]);
  const selected = selectedKey ? selectedKey.toLowerCase() : null;
  const shown = useMemo(
    () => selectMapLinks(links, { mode, selectedKey: selected }),
    [links, mode, selected]
  );

  const setMode = (next: MapLinkMode) => {
    setModeState(next);
    saveLinkMode(next);
    if (next === 'off' && panel.kind === 'link') setPanel(NO_PANEL);
  };
  const close = useCallback(() => setPanel(NO_PANEL), []);

  // A tap on the map itself closes the card or sheet.
  useMapEvents({ click: close });

  useEffect(() => {
    if (panel.kind === 'none') return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') close();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [panel.kind, close]);

  const cardLink = panel.kind === 'link' ? (shown.find((l) => l.key === panel.key) ?? null) : null;
  const touches = (l: MapLink, key: string | null) => key != null && (l.a === key || l.b === key);
  const isLit = (l: MapLink) => touches(l, selected) || l.key === cardLink?.key;
  const anyLit = selected != null || cardLink != null;

  const legendBody = (
    <LegendBody
      hours={hours}
      mode={mode}
      onMode={setMode}
      shownCount={shown.length}
      totalCount={links.length}
      loaded={graph.data != null}
      error={graph.error}
      onRetry={graph.retry}
      showArrowsHint={selected != null}
      extra={compact ? markerLegend : undefined}
    />
  );

  return (
    <>
      {paneReady &&
        shown.map((link) => {
          const lit = isLit(link);
          return (
            <Polyline
              key={`${link.key}${lit ? ':lit' : ''}`}
              positions={link.positions}
              pane={LINKS_PANE}
              interactive={false}
              pathOptions={linkPathOptions(link.count, link.quality, lit, anyLit)}
            />
          );
        })}
      {paneReady &&
        shown.map((link) => (
          <Polyline
            key={`hit:${link.key}`}
            positions={link.positions}
            pane={LINKS_PANE}
            bubblingMouseEvents={false}
            pathOptions={{ color: '#000', opacity: 0, weight: HIT_WEIGHT }}
            eventHandlers={{ click: () => setPanel({ kind: 'link', key: link.key }) }}
          >
            {!compact && (
              <Tooltip sticky>
                {link.aName} and {link.bName}: heard {times(link.count)}
                {link.snr != null ? `, SNR ${link.snr.toFixed(1)} dB` : ''}
              </Tooltip>
            )}
          </Polyline>
        ))}
      {paneReady &&
        shown.filter(isLit).flatMap((link) => {
          const [pa, pb] = link.positions;
          const color = QUALITY_COLORS[link.quality];
          const arrows = [];
          if (link.aToB > 0)
            arrows.push(
              <Marker
                key={`arrow:${link.key}:ab`}
                position={along(pa, pb, 0.6)}
                icon={arrowIcon(color, screenAngle(pa, pb))}
                interactive={false}
                keyboard={false}
                pane={LINKS_PANE}
              />
            );
          if (link.bToA > 0)
            arrows.push(
              <Marker
                key={`arrow:${link.key}:ba`}
                position={along(pb, pa, 0.6)}
                icon={arrowIcon(color, screenAngle(pb, pa))}
                interactive={false}
                keyboard={false}
                pane={LINKS_PANE}
              />
            );
          return arrows;
        })}

      {cardLink ? (
        <LinkCard link={cardLink} compact={compact} onClose={close} />
      ) : compact ? (
        panel.kind === 'legend' ? (
          <div
            ref={shieldFromMap}
            role="dialog"
            aria-label="Map legend"
            data-testid="othex-map-legend"
            className="absolute inset-x-0 bottom-0 z-[1000] max-h-[70%] overflow-y-auto rounded-t-othex bg-card px-4 pb-4 pt-2 text-sm text-muted-foreground"
          >
            <div className="flex items-center justify-between">
              <span className="text-foreground">Map legend</span>
              <CloseButton label="Close map legend" onClick={close} />
            </div>
            {legendBody}
          </div>
        ) : (
          <button
            ref={shieldFromMap}
            type="button"
            onClick={() => setPanel({ kind: 'legend' })}
            aria-haspopup="dialog"
            data-testid="othex-map-legend-pill"
            className="absolute bottom-6 left-3 z-[1000] min-h-[44px] rounded-full bg-card/95 px-4 text-sm text-foreground [@media(max-height:499px)]:left-[60px]"
          >
            Legend
            {mode !== 'off' && graph.data ? ` · ${shown.length} links` : ''}
          </button>
        )
      ) : (
        <div
          ref={shieldFromMap}
          data-testid="othex-map-legend"
          className="absolute bottom-6 left-3 z-[1000] w-60 rounded-othex bg-card/95 p-3 text-xs text-muted-foreground"
        >
          {legendBody}
        </div>
      )}
    </>
  );
}

function CloseButton({ label, onClick }: { label: string; onClick: () => void }) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-label={label}
      className="-mr-2 inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-othex text-muted-foreground hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
    >
      <X className="h-5 w-5" aria-hidden="true" />
    </button>
  );
}

function LegendBody({
  hours,
  mode,
  onMode,
  shownCount,
  totalCount,
  loaded,
  error,
  onRetry,
  showArrowsHint,
  extra,
}: {
  hours: number;
  mode: MapLinkMode;
  onMode: (m: MapLinkMode) => void;
  shownCount: number;
  totalCount: number;
  loaded: boolean;
  error: string | null;
  onRetry: () => void;
  showArrowsHint: boolean;
  extra?: ReactNode;
}) {
  const summary =
    mode === 'off'
      ? 'Links hidden'
      : !loaded
        ? 'Links loading'
        : mode === 'all' || shownCount === totalCount
          ? `Showing all ${totalCount} links`
          : `Showing ${shownCount} of ${totalCount} links`;
  return (
    <div className="space-y-2">
      <p>{summary}</p>
      <div className="flex gap-1" role="group" aria-label="Links on the map">
        {(['off', 'quiet', 'all'] as const).map((m) => (
          <button
            key={m}
            type="button"
            onClick={() => onMode(m)}
            aria-pressed={mode === m}
            className={cn(
              'min-h-[44px] flex-1 rounded-othex px-2 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
              mode === m
                ? 'bg-primary text-primary-foreground'
                : 'bg-surface-3 text-muted-foreground hover:bg-accent'
            )}
          >
            {MODE_LABELS[m]}
          </button>
        ))}
      </div>
      {mode === 'quiet' && (
        <p className="text-faint">
          Signal readings, the {QUIET_TOP_N} busiest, and the selected node's links.
        </p>
      )}
      {mode !== 'off' && (
        <ul className="space-y-1">
          {(Object.keys(QUALITY_COLORS) as SnrQuality[]).map((q) => (
            <li key={q} className="flex items-center gap-2">
              <span
                aria-hidden="true"
                className="inline-block h-0.5 w-5"
                style={{ backgroundColor: QUALITY_COLORS[q] }}
              />
              {QUALITY_LABELS[q]}
            </li>
          ))}
        </ul>
      )}
      {mode !== 'off' && hours >= MAX_GRAPH_HOURS && (
        <p className="text-faint">Links cover the last 90 days, the longest history kept.</p>
      )}
      {mode !== 'off' && showArrowsHint && (
        <p className="text-faint">Arrows point from the sender to the node that heard it.</p>
      )}
      {mode !== 'off' && error && (
        <div className="flex items-center justify-between gap-2">
          <span>Links unavailable right now.</span>
          <button
            type="button"
            onClick={onRetry}
            className="min-h-[44px] rounded-othex bg-primary px-3 text-sm text-primary-foreground"
          >
            Retry
          </button>
        </div>
      )}
      {extra}
    </div>
  );
}

function LinkCard({
  link,
  compact,
  onClose,
}: {
  link: MapLink;
  compact: boolean;
  onClose: () => void;
}) {
  const quality = link.snr != null ? link.quality : 'unknown';
  const signal =
    link.snr != null
      ? `SNR ${link.snr.toFixed(1)} dB, ${QUALITY_WORDS[quality]}`
      : 'No signal reading';
  const nodeButton = (key: string, name: string) => (
    <button
      type="button"
      onClick={() => openNodePage(key)}
      className="min-h-[44px] max-w-full truncate bg-transparent p-0 text-left text-primary underline-offset-2 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      title={`Open ${name}`}
    >
      {name}
    </button>
  );
  return (
    <div
      ref={shieldFromMap}
      role="dialog"
      aria-label={`Link between ${link.aName} and ${link.bName}`}
      data-testid="othex-map-link-card"
      className={cn(
        'absolute z-[1000] bg-card text-sm text-muted-foreground',
        compact
          ? 'inset-x-0 bottom-0 max-h-[70%] overflow-y-auto rounded-t-othex px-4 pb-4 pt-2'
          : 'bottom-6 left-2 w-72 rounded-othex p-3'
      )}
    >
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <p className="flex items-center gap-2 text-foreground">
            <span
              aria-hidden="true"
              className="inline-block h-2 w-2 shrink-0 rounded-full"
              style={{ backgroundColor: QUALITY_COLORS[quality] }}
            />
            {signal}
          </p>
          <p className="text-faint">
            Heard {times(link.count)}, last {timeAgo(link.lastHeard)}
          </p>
        </div>
        <CloseButton label="Close link details" onClick={onClose} />
      </div>
      <div className="mt-1 flex flex-col">
        {nodeButton(link.a, link.aName)}
        {nodeButton(link.b, link.bName)}
      </div>
      <ul className="mt-1 space-y-1 text-faint">
        {link.aToB > 0 && (
          <li>
            {link.bName} heard {link.aName} {times(link.aToB)}
          </li>
        )}
        {link.bToA > 0 && (
          <li>
            {link.aName} heard {link.bName} {times(link.bToA)}
          </li>
        )}
      </ul>
    </div>
  );
}

/** Popup action under a map marker: open that node's page (44 px). */
export function OthexNodePopupLink({
  publicKey,
  className,
}: {
  publicKey: string;
  className?: string;
}) {
  return (
    <button
      type="button"
      className={cn(
        'inline-flex min-h-[44px] items-center rounded-othex bg-surface-3 px-3 text-sm text-foreground hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
        className
      )}
      onClick={(event) => {
        event.stopPropagation();
        openNodePage(publicKey);
      }}
    >
      View node
    </button>
  );
}

export default OthexMapLinks;
