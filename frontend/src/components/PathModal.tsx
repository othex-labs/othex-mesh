import { useState, lazy, Suspense } from 'react';
import { ExternalLink, Map as MapIcon, RotateCw } from 'lucide-react';
import type { Contact, RadioConfig, MessagePath } from '../types';
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription } from './ui/dialog';
import {
  resolvePath,
  calculateDistance,
  isValidLocation,
  formatDistance,
  type SenderInfo,
  type ResolvedPath,
} from '../utils/pathUtils';
import { formatTime } from '../utils/messageParser';
import { useDistanceUnit } from '../contexts/DistanceUnitContext';
import { cn } from '@/lib/utils';
import { HopPanel } from '../othex/HopPanel'; // Othex: resolved hops + heard N times
import { HopChain, type HopChainNode } from '../othex/HopChain';
import { openNodePage } from '../othex/nav';
import { fmt } from '../othex/format';
import { confirmRadioAction } from '../othex/ConfirmDialog';
import { useMeshHeard } from '../othex/chat/meshHeard'; // Othex 1.1.7: "mesh 33"
import { meshAllowsResend, meshCount, type MeshInfo } from '../othex/chat/messageMeta';

const PathRouteMap = lazy(() =>
  import('./PathRouteMap').then((m) => ({ default: m.PathRouteMap }))
);

/** Othex look: deep-teal filled resend buttons (they go on air after a confirm). */
const RESEND_BUTTON =
  'inline-flex min-h-11 flex-col items-center justify-center rounded-othex bg-primary px-4 py-2 text-sm text-primary-foreground hover:bg-primary/90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring';

/** Othex look: quiet filled pill, 44 px tall. */
const PILL =
  'inline-flex min-h-11 items-center justify-center gap-2 rounded-full bg-surface-2 px-4 text-sm text-foreground hover:bg-surface-3 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50';

interface PathModalProps {
  open: boolean;
  onClose: () => void;
  paths: MessagePath[];
  senderInfo: SenderInfo;
  contacts: Contact[];
  config: RadioConfig | null;
  messageId?: number;
  packetId?: number | null;
  isOutgoingChan?: boolean;
  isResendable?: boolean;
  onResend?: (messageId: number, newTimestamp?: boolean) => void;
  onAnalyzePacket?: () => void;
}

/**
 * Othex: a locally resolved route as a HopChain (used when there is no
 * message id for the server-side hop report).
 */
export function hopChainFromResolved(
  resolved: ResolvedPath,
  senderKey: string | null | undefined,
  reading: { snr?: number | null; rssi?: number | null }
): HopChainNode[] {
  const nodes: HopChainNode[] = [
    {
      id: 'start',
      role: 'start',
      publicKey: senderKey && senderKey.length === 64 ? senderKey : null,
      name: resolved.sender.name || null,
      prefix: resolved.sender.prefix,
    },
  ];
  resolved.hops.forEach((hop, i) => {
    const [first, ...others] = hop.matches;
    nodes.push({
      id: `hop-${i}`,
      role: 'hop',
      prefix: hop.prefix,
      publicKey: first?.public_key ?? null,
      name: first ? first.name || null : 'Unknown repeater',
      unknown: !first,
      ambiguous: others.length > 0,
      candidates: others.map((c) => ({
        publicKey: c.public_key,
        name: c.name || c.public_key.slice(0, 12),
        detail: isValidLocation(c.lat, c.lon) ? null : 'no location heard',
      })),
    });
  });
  nodes.push({
    id: 'end',
    role: 'end',
    publicKey: resolved.receiver.publicKey ?? null,
    name: resolved.receiver.name || 'This radio',
    prefix: resolved.receiver.prefix,
    snr: reading.snr ?? null,
    rssi: reading.rssi ?? null,
  });
  return nodes;
}

export function PathModal({
  open,
  onClose,
  paths,
  senderInfo,
  contacts,
  config,
  messageId,
  packetId,
  isOutgoingChan,
  isResendable,
  onResend,
  onAnalyzePacket,
}: PathModalProps) {
  const { distanceUnit } = useDistanceUnit();
  const km = (v: number) => formatDistance(v, distanceUnit);
  const [mapModalIndex, setMapModalIndex] = useState<number | null>(null);
  // Othex: a route map opened from the hop panel (our resolved hops).
  const [othexRoute, setOthexRoute] = useState<{ resolved: ResolvedPath; title: string } | null>(
    null
  );
  // Othex: with a message id the hop panel shows every route; the local
  // per-path chains below would repeat it, so they only show without one.
  const othexHops = messageId !== undefined;
  const hasResendActions = isOutgoingChan && messageId !== undefined && onResend;
  const hasPaths = paths.length > 0;
  // Othex 1.1.7: what the mesh analyzer saw (the record the chat chip uses; no
  // extra lookup). Once the mesh heard it, the same packet is not sent again.
  const tracksMesh = !!isOutgoingChan && messageId !== undefined;
  const meshRecord = useMeshHeard(messageId ?? -1, tracksMesh);
  const mesh: MeshInfo = tracksMesh ? (meshRecord === undefined ? 'loading' : meshRecord) : null;
  const meshSeen = meshCount(mesh);
  const meshTimes = `${meshSeen} ${meshSeen === 1 ? 'time' : 'times'}`;
  const offerSameResend = !!isResendable && meshAllowsResend(mesh);
  const showAnalyzePacket = hasPaths && packetId != null && onAnalyzePacket;

  const resolvedPaths = hasPaths
    ? paths.map((p) => ({
        ...p,
        resolved: resolvePath(p.path, senderInfo, contacts, config, p.path_len),
      }))
    : [];

  const hasSinglePath = paths.length === 1;
  const first = resolvedPaths[0]?.resolved;
  const straightKm =
    first &&
    isValidLocation(first.sender.lat, first.sender.lon) &&
    isValidLocation(first.receiver.lat, first.receiver.lon)
      ? calculateDistance(
          first.sender.lat,
          first.sender.lon,
          first.receiver.lat,
          first.receiver.lon
        )
      : null;

  const openNode = (key: string) => {
    onClose();
    openNodePage(key);
  };

  // Othex: routes resolved here from the stored paths; shown without a
  // message id, and as the fallback when the hop report fails.
  const resend = async (newTimestamp: boolean) => {
    if (!hasResendActions) return;
    const ok = await confirmRadioAction(
      newTimestamp
        ? {
            title: 'Resend as a new message?',
            sends:
              meshSeen > 0
                ? `The mesh analyzer already saw this message ${meshTimes}. A fresh copy goes out on the channel, and everyone who got the first one sees a duplicate.`
                : 'A fresh copy of this message on the channel. Others see it as a duplicate.',
            confirmLabel: 'Resend as new',
          }
        : {
            title: 'Resend this message?',
            sends: 'The same message again; only repeaters that missed it pass it on.',
            confirmLabel: 'Resend',
          }
    );
    if (!ok) return;
    onResend(messageId, newTimestamp);
    onClose();
  };

  const localRoutes = hasPaths ? (
    <>
      {straightKm != null && (
        <p className="text-sm text-muted-foreground">Straight line: {km(straightKm)}</p>
      )}

      {resolvedPaths.map((pathData, index) => {
        const reading = [
          pathData.snr != null ? `SNR ${fmt(pathData.snr, 'dB', 1)}` : null,
          pathData.rssi != null ? `RSSI ${pathData.rssi} dBm` : null,
        ]
          .filter(Boolean)
          .join(' · ');
        const total = pathData.resolved.totalDistances?.[0];
        return (
          <div
            key={index}
            className="space-y-2 rounded-othex bg-surface-1 p-3"
            data-testid="othex-local-route"
          >
            <p className="text-sm text-foreground">
              {hasSinglePath ? 'Route' : `Route ${index + 1}`}
              <span className="text-muted-foreground">
                {' '}
                · received {formatTime(pathData.received_at)}
              </span>
            </p>
            <HopChain
              nodes={hopChainFromResolved(pathData.resolved, senderInfo.publicKeyOrPrefix, {
                snr: pathData.snr,
                rssi: pathData.rssi,
              })}
              label={`Route from ${pathData.resolved.sender.name || 'the sender'}`}
              onOpenNode={openNode}
            />
            {(reading || total != null) && (
              <p className="text-xs text-muted-foreground">
                {[
                  reading ? `last hop ${reading}` : null,
                  total != null
                    ? `${pathData.resolved.hasGaps ? 'at least ' : ''}${km(total)} covered`
                    : null,
                ]
                  .filter(Boolean)
                  .join(' · ')}
              </p>
            )}
            <button type="button" className={PILL} onClick={() => setMapModalIndex(index)}>
              <MapIcon className="h-4 w-4" aria-hidden="true" />
              Map route
            </button>
          </div>
        );
      })}
    </>
  ) : null;

  return (
    <Dialog open={open} onOpenChange={(isOpen) => !isOpen && onClose()}>
      <DialogContent className="flex max-h-[85dvh] max-w-md flex-col gap-3 border-none">
        <DialogHeader>
          <DialogTitle className="font-normal">
            {hasPaths
              ? hasSinglePath
                ? 'Message route'
                : `Message routes (${paths.length})`
              : 'Message status'}
          </DialogTitle>
          <DialogDescription>
            {!hasPaths
              ? meshSeen > 0
                ? `No echo heard here, but the mesh analyzer saw it ${meshTimes}.`
                : 'No echoes heard yet. Echoes show up when repeaters pass your message on.'
              : `${hasSinglePath ? 'One route' : `${paths.length} routes`} through the mesh. Repeaters are matched from adverts we have heard; a ? marks a best guess.`}
          </DialogDescription>
        </DialogHeader>

        {/* Othex 1.1.7: no echo here; the analyzer's count and page (with echoes, the hop panel has them) */}
        {!hasPaths && mesh && mesh !== 'loading' && (
          <div className="space-y-1 rounded-othex bg-surface-1 p-3" data-testid="othex-mesh-block">
            <p className="text-sm text-foreground">
              {meshSeen > 0
                ? `Mesh analyzer: seen ${meshTimes}`
                : mesh.done
                  ? mesh.observers === null
                    ? 'Mesh analyzer: no answer'
                    : 'Mesh analyzer: not seen'
                  : 'Mesh analyzer: checking'}
            </p>
            <a
              href={mesh.url}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex min-h-[44px] items-center gap-1 text-sm text-primary underline-offset-2 hover:underline"
            >
              Open in the mesh analyzer <ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />
            </a>
          </div>
        )}

        {hasPaths && (
          <div className="flex-1 space-y-3 overflow-y-auto py-1">
            {showAnalyzePacket ? (
              <button type="button" className={PILL} onClick={onAnalyzePacket}>
                Analyze packet
              </button>
            ) : null}

            {/* Othex: hop names, distances, heard N times, wider-mesh lookup */}
            <HopPanel
              messageId={messageId}
              onNavigate={onClose}
              onMapRoute={(resolved, title) => setOthexRoute({ resolved, title })}
              fallback={localRoutes}
            />

            {!othexHops && localRoutes}

            {/* Map modal — opens when a "Map route" button is clicked */}
            <Dialog
              open={mapModalIndex !== null || othexRoute !== null}
              onOpenChange={(open) => {
                if (!open) {
                  setMapModalIndex(null);
                  setOthexRoute(null);
                }
              }}
            >
              <DialogContent className="border-none sm:max-w-2xl">
                <DialogHeader>
                  <DialogTitle className="font-normal">
                    {othexRoute
                      ? othexRoute.title
                      : mapModalIndex !== null && !hasSinglePath
                        ? `Route ${mapModalIndex + 1} map`
                        : 'Route map'}
                  </DialogTitle>
                  <DialogDescription>Known places along this route.</DialogDescription>
                </DialogHeader>
                {(othexRoute !== null || mapModalIndex !== null) && (
                  <Suspense
                    fallback={
                      <div
                        className="animate-pulse rounded-othex bg-surface-2"
                        style={{ height: 400 }}
                      />
                    }
                  >
                    <PathRouteMap
                      resolved={othexRoute?.resolved ?? resolvedPaths[mapModalIndex!].resolved}
                      senderInfo={senderInfo}
                      height={400}
                    />
                  </Suspense>
                )}
              </DialogContent>
            </Dialog>
          </div>
        )}

        <div className="flex flex-col gap-2">
          {hasResendActions && (
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
              {offerSameResend && (
                <button type="button" className={RESEND_BUTTON} onClick={() => void resend(false)}>
                  <span className="inline-flex items-center gap-2">
                    <RotateCw className="h-4 w-4" aria-hidden="true" />
                    Resend
                  </span>
                  <span className="text-xs opacity-80">Only new repeaters pass it on</span>
                </button>
              )}
              <button type="button" className={RESEND_BUTTON} onClick={() => void resend(true)}>
                <span className="inline-flex items-center gap-2">
                  <RotateCw className="h-4 w-4" aria-hidden="true" />
                  Resend as new
                </span>
                <span className="text-xs opacity-80">
                  {meshSeen > 0
                    ? `The mesh saw it ${meshTimes}; a copy is a duplicate`
                    : 'Shows as a duplicate to others'}
                </span>
              </button>
            </div>
          )}
          <button
            type="button"
            className={
              hasResendActions
                ? cn(PILL, 'rounded-othex')
                : 'inline-flex min-h-11 items-center justify-center rounded-othex bg-primary px-4 text-sm text-primary-foreground hover:bg-primary/90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring'
            }
            onClick={onClose}
          >
            Close
          </button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
