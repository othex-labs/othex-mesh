import { useEffect, useState, type ReactNode } from 'react';
import { Map as MapIcon } from 'lucide-react';

import type { Contact } from '../types';
import { useDistanceUnit } from '../contexts/DistanceUnitContext';
import { formatDistance, type ResolvedPath } from '../utils/pathUtils';
import { AnalyzerLink } from './AnalyzerLink';
import { onAnalyzerSwitch } from './chat/meshHeard';
import { openNodePage } from './nav';
import {
  analyzerPacketUrl,
  othexApi,
  useOthexData,
  type AnalyzerPacket,
  type HeardPath,
  type MessagePathReport,
  type NodeSummary,
  useAnalyzerLookupsOn,
} from './networkApi';
import { fmt, QUALITY_COLORS, shortKey, snrQuality, timeAgo } from './format';
import {
  HopChain,
  hopChainFromPath,
  isReceiverReading,
  pickRouteHighlights,
  type RouteTag,
} from './HopChain';
import { Banner, PageSkeleton, Section, SectionGroup } from './ui';

/**
 * Othex: per-message hop panel. Leads with a route picture (sender ->
 * repeaters -> our radio) for the shortest, strongest and latest routes;
 * full readings, the other routes, our radios and the wider mesh sit
 * underneath, one open at a time.
 */
export function HopPanel({
  messageId,
  onNavigate,
  onMapRoute,
  fallback,
}: {
  messageId?: number;
  /** Shown under the warning when the hop report fails (e.g. locally known routes). */
  fallback?: ReactNode;
  /** Called before leaving for a node page or the map (close the dialog). */
  onNavigate?: () => void;
  /** Show this route on a map (the caller owns the map dialog). */
  onMapRoute?: (resolved: ResolvedPath, title: string) => void;
}) {
  const report = useOthexData<MessagePathReport | null>(
    (signal) =>
      messageId == null ? Promise.resolve(null) : othexApi.messagePath(messageId, signal),
    [messageId],
    undefined,
    { key: messageId == null ? 'none' : String(messageId) }
  );
  const hash = report.data?.packet_hash ?? null;
  const analyzer = useOthexData<AnalyzerPacket | null>(
    (signal) => (hash ? othexApi.analyzerPacket(hash, signal) : Promise.resolve(null)),
    [hash]
  );

  if (messageId == null) return null;
  if (report.loading && !report.data) {
    return <PageSkeleton rows={3} header={false} label="Resolving hops" />;
  }
  if (report.error || !report.data) {
    return (
      <>
        <Banner tone="warn" action={{ label: 'Retry', onClick: report.retry }}>
          Hop details are not available right now{report.error ? ` (${report.error})` : ''}.
        </Banner>
        {fallback}
      </>
    );
  }

  const data = report.data;
  const openNode = (key: string) => {
    onNavigate?.();
    openNodePage(key);
  };
  const highlights = data.paths.length > 1 ? pickRouteHighlights(data.paths) : [];
  const featured =
    data.paths.length > 1 ? highlights.map((h) => h.index) : data.paths.map((_, i) => i);
  const tagsFor = new Map(highlights.map((h) => [h.index, h.tags]));
  const others = data.paths.map((_, i) => i).filter((i) => !featured.includes(i));
  const routes = data.paths.length;

  return (
    <section className="space-y-3 text-sm" aria-label="Hop details" data-testid="othex-hop-panel">
      <p className="text-muted-foreground">
        From {data.sender.name ?? 'unknown sender'} to {data.receiver.name ?? 'this radio'}
        {data.heard_count > 0 && <>, heard {data.heard_count}× in total</>}
        {routes > 1 && <> over {routes} routes</>}
      </p>

      {routes === 0 && (
        <p className="text-muted-foreground">No paths were recorded for this message.</p>
      )}

      <SectionGroup>
        {featured.map((i) => (
          <RouteCard
            key={`f-${i}`}
            id={`route-${i}`}
            path={data.paths[i]}
            report={data}
            tags={tagsFor.get(i) ?? []}
            onOpenNode={openNode}
            onMapRoute={onMapRoute}
          />
        ))}

        {others.length > 0 && (
          <Section
            id="other-routes"
            title={`Other routes (${others.length})`}
            summary={others
              .slice(0, 3)
              .map((i) => hopsLabel(data.paths[i]))
              .join(', ')}
          >
            <SectionGroup>
              {others.map((i) => (
                <RouteCard
                  key={`o-${i}`}
                  id={`route-${i}`}
                  path={data.paths[i]}
                  report={data}
                  tags={[]}
                  onOpenNode={openNode}
                  onMapRoute={onMapRoute}
                />
              ))}
            </SectionGroup>
          </Section>
        )}

        {data.heard_by.length > 0 && (
          <Section
            id="heard-by"
            title="Heard by our radios"
            summary={data.heard_by.map((r) => r.radio ?? 'Radio').join(', ')}
          >
            <ul className="space-y-1">
              {data.heard_by.map((row, i) => (
                <li key={i} className="text-muted-foreground">
                  {row.radio ?? 'Radio'}: {row.path ? row.path.toUpperCase() : 'direct'}
                  {row.snr != null && <>, SNR {fmt(row.snr, 'dB', 1)}</>}
                  {row.rssi != null && <>, RSSI {fmt(row.rssi, 'dBm')}</>}
                </li>
              ))}
            </ul>
          </Section>
        )}

        <AnalyzerBlock
          hash={hash}
          analyzer={analyzer.data}
          loading={analyzer.loading}
          onSwitch={analyzer.retry}
        />
      </SectionGroup>
    </section>
  );
}

function hopsLabel(path: HeardPath): string {
  const hops = path.hops.length;
  return hops === 0 ? 'Direct' : `${hops} hop${hops === 1 ? '' : 's'}`;
}

function hasPlace(n: { lat: number | null; lon: number | null }) {
  return n.lat != null && n.lon != null && !(n.lat === 0 && n.lon === 0);
}

/** Our resolved hops in the shape the route map understands. */
export function toResolvedPath(report: MessagePathReport, path: HeardPath): ResolvedPath {
  const receiver = path.receiver ?? report.receiver;
  const asContact = (n: NodeSummary) =>
    ({
      public_key: n.public_key ?? '',
      name: n.name,
      lat: n.lat,
      lon: n.lon,
      type: n.type,
    }) as unknown as Contact;
  const prefixOf = (n: NodeSummary) => (n.public_key ?? '').slice(0, 2).toUpperCase();
  return {
    sender: {
      name: report.sender.name ?? 'Sender',
      prefix: prefixOf(report.sender),
      lat: report.sender.lat,
      lon: report.sender.lon,
    },
    hops: path.hops.map((h) => ({
      prefix: h.prefix.toUpperCase(),
      matches: h.public_key ? [asContact(h)] : [],
      distanceFromPrev: h.distance_km,
    })),
    receiver: {
      name: receiver.name ?? 'This radio',
      prefix: prefixOf(receiver),
      lat: receiver.lat,
      lon: receiver.lon,
      publicKey: receiver.public_key,
    },
    totalDistances: path.total_km != null ? [path.total_km] : null,
    hasGaps: !path.complete,
  };
}

function RouteCard({
  id,
  path,
  report,
  tags,
  onOpenNode,
  onMapRoute,
}: {
  id: string;
  path: HeardPath;
  report: MessagePathReport;
  tags: RouteTag[];
  onOpenNode: (key: string) => void;
  onMapRoute?: (resolved: ResolvedPath, title: string) => void;
}) {
  const { distanceUnit } = useDistanceUnit();
  const km = (v: number) => formatDistance(v, distanceUnit);
  const receiver = path.receiver ?? report.receiver;
  const nodes = hopChainFromPath(path, report.sender, receiver, km);
  const placed =
    [report.sender, receiver, ...path.hops].filter((n) => n.public_key && hasPlace(n)).length >= 2;
  const title = hopsLabel(path);
  const into = receiver.name ?? 'this radio';
  const readingsSummary = [
    path.snr != null ? `SNR ${fmt(path.snr, 'dB', 1)} into ${into}` : null,
    path.total_km != null ? `${path.complete ? '' : 'at least '}${km(path.total_km)}` : null,
  ]
    .filter(Boolean)
    .join(' · ');
  return (
    <div className="space-y-2 rounded-othex bg-surface-1 p-3" data-testid="othex-heard-path">
      {tags.length > 0 && (
        <p className="text-xs text-accent-teal" data-testid="othex-route-tags">
          {tags.join(' · ')}
        </p>
      )}
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
        <span className="text-foreground">
          {title}
          <span className="text-muted-foreground"> · heard {path.heard_count}×</span>
        </span>
        <span className="text-xs text-muted-foreground">last {timeAgo(path.last_heard)}</span>
      </div>
      <HopChain
        nodes={nodes}
        label={`Route from ${report.sender.name ?? 'the sender'}`}
        onOpenNode={onOpenNode}
      />
      {onMapRoute && placed && (
        <button
          type="button"
          className="inline-flex min-h-11 items-center gap-2 rounded-full bg-surface-2 px-4 text-sm text-foreground hover:bg-surface-3"
          onClick={() => onMapRoute(toResolvedPath(report, path), `${title} route`)}
        >
          <MapIcon className="h-4 w-4" aria-hidden="true" />
          Map route
        </button>
      )}
      <Section
        id={`${id}-readings`}
        title="Readings"
        summary={readingsSummary || 'Per-hop details'}
      >
        <ol className="space-y-2 text-xs text-muted-foreground">
          {path.hops.map((hop, i) => {
            const copied = i === path.hops.length - 1 && isReceiverReading(hop, path);
            const quality = snrQuality(hop.snr);
            return (
              <li key={hop.index}>
                <span className="font-mono">{hop.prefix.toUpperCase()}</span>{' '}
                <span className="text-foreground/80">
                  {hop.public_key ? (hop.name ?? shortKey(hop.public_key)) : 'Unknown repeater'}
                </span>
                {hop.ambiguous && <> (best guess)</>}
                {hop.public_key && <> · heard {timeAgo(hop.last_heard)}</>}
                {hop.distance_km != null && <> · {km(hop.distance_km)} from the previous hop</>}
                {!copied && hop.snr != null && (
                  <>
                    {' · '}
                    <span style={{ color: QUALITY_COLORS[quality] }}>
                      SNR {fmt(hop.snr, 'dB', 1)}
                    </span>
                  </>
                )}
                {!copied && hop.rssi != null && <> · RSSI {fmt(hop.rssi, 'dBm')}</>}
              </li>
            );
          })}
          <li data-testid="othex-receiver-leg">
            Into {into}: SNR {fmt(path.snr, 'dB', 1)}, RSSI {fmt(path.rssi, 'dBm')}
            {path.best_snr != null && path.heard_count > 1 && (
              <>, best SNR {fmt(path.best_snr, 'dB', 1)}</>
            )}
            {path.to_receiver_km != null && <>, {km(path.to_receiver_km)}</>}
          </li>
          {path.total_km != null && (
            <li>
              Route length {path.complete ? '' : 'at least '}
              {km(path.total_km)}
            </li>
          )}
          <li>
            First heard {timeAgo(path.first_heard)}, last {timeAgo(path.last_heard)}
            {path.path ? (
              <>
                {' · '}path <span className="font-mono">{path.path.toUpperCase()}</span>
              </>
            ) : null}
          </li>
        </ol>
      </Section>
    </div>
  );
}

function AnalyzerBlock({
  hash,
  analyzer,
  loading,
  onSwitch,
}: {
  hash: string | null;
  analyzer: AnalyzerPacket | null;
  loading: boolean;
  /** Ask the analyzer again: the lookups switch changed while the panel is open. */
  onSwitch: () => void;
}) {
  const [all, setAll] = useState(false);
  // 1.2.0: the switch can change on another device while this panel is open. The
  // link goes at once when it goes off, and the analyzer is asked again either way.
  const lookupsOn = useAnalyzerLookupsOn();
  useEffect(() => onAnalyzerSwitch(() => onSwitch()), [onSwitch]);
  if (!hash) return null;
  let summary: string;
  if (loading && !analyzer) summary = 'Asking the mesh analyzer...';
  else if (analyzer?.lookups_off) summary = 'Analyzer lookups are off (Settings > Mesh analyzer).';
  else if (!analyzer || !analyzer.available) summary = 'Analyzer unavailable right now.';
  else if (!analyzer.found) summary = 'The analyzer has not seen this packet.';
  // 1.2.0: the count is of observations (times seen), not of distinct observers
  else
    summary = `Seen ${analyzer.observation_count} time${
      analyzer.observation_count === 1 ? '' : 's'
    } on the mesh analyzer.`;
  const observers = analyzer?.observations ?? [];
  const shown = all ? observers : observers.slice(0, OBSERVATION_ROWS);
  const total = Math.max(analyzer?.observation_count ?? 0, observers.length);
  // 1.2.0: no link while lookups are off or the answer is not in yet (as 973191f does)
  const linkOk = lookupsOn && Boolean(analyzer) && !analyzer?.lookups_off;
  return (
    <div data-testid="othex-analyzer">
      <Section id="wider-mesh" title="Mesh analyzer" summary={summary}>
        <div className="space-y-1">
          <p className="text-muted-foreground">{summary}</p>
          {observers.length > 0 && (
            <ul className="space-y-0.5 text-xs text-muted-foreground">
              {shown.map((o, i) => (
                <li key={i}>
                  {o.observer ?? 'Observer'}
                  {o.region ? ` (${o.region})` : ''}
                  {o.snr != null && <>, SNR {fmt(o.snr, 'dB', 1)}</>}
                </li>
              ))}
            </ul>
          )}
          {shown.length < total && (
            <div className="flex flex-wrap items-center gap-x-3 text-xs text-muted-foreground">
              <span data-testid="othex-analyzer-showing">
                Showing {shown.length} of {total}
              </span>
              {shown.length < observers.length && (
                <button
                  type="button"
                  className="min-h-[44px] rounded-md px-2 text-sm text-primary hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                  onClick={() => setAll(true)}
                >
                  Show all {observers.length}
                </button>
              )}
            </div>
          )}
          {linkOk && <AnalyzerLink href={analyzerPacketUrl(hash)} />}
        </div>
      </Section>
    </div>
  );
}

const OBSERVATION_ROWS = 8;

export default HopPanel;
